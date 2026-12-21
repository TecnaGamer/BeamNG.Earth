"""The settings page's "Restart world server" (server/srvrestart.py, 2026-11-15), without a game or a real server:
  - the start-time view of the settings read only at a start (the Experimental switches with their version rule, the
    ground grid with its preset rule, the cores, the priority, the 3dmr.eu models), the supervisor's part of it handed
    over in the environment (START_ENV) and taken over by the server for those keys only;
  - the supervisors' rate limit (never a restart loop) and that only EXIT_CODE is a restart;
  - the server's side: a request refused without a supervisor or before it serves, accepted with one (the answer goes
    out first, then main_async's stop), serve() returning with every connection closed, and the clean exit (finish: the
    worker processes stopped, the exit handlers run, exit code EXIT_CODE) in a child process;
  - the launcher's RestartingServer (started again on EXIT_CODE with the settings read again, never on a crash or while
    stopping, at most MAX_RESTARTS) and start.py's loop, with fake processes.
"""
import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent
ROOT = SERVER.parent
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import experimental  # noqa: E402
import protocol  # noqa: E402
import srvrestart  # noqa: E402


def write_settings(folder, d):
    os.makedirs(os.path.join(folder, "settings"), exist_ok=True)
    with open(os.path.join(folder, "settings", "beamngEarth.json"), "w", encoding="utf-8") as f:
        json.dump(d, f)
    return folder


class ViewTest(unittest.TestCase):
    def test_defaults(self):
        v = srvrestart.view({})
        self.assertEqual(v["groundGrid"], "1")
        self.assertEqual(v["serverCores"], "auto")
        self.assertEqual(v["serverPriority"], "low")
        self.assertIs(v["models3dmr"], True)
        for sid in experimental.IDS:
            self.assertIs(v[sid], sid in experimental.DEFAULT_ON, sid)      # (on by default: tq279)
        self.assertEqual(srvrestart.view(None), v, "no file: the defaults")

    def test_a_run_without_a_supervisor_shows_what_it_runs(self):
        # (earthd --user-dir by hand: the file's default-on switches were never applied, Codex r277 #5)
        v, _ = srvrestart.start_view(None, environ={}, settings={"version": 5})
        self.assertFalse(v["expDropRails"])
        v, _ = srvrestart.start_view(None, environ={"BNE_DROP_RAILS": "on"}, settings={"version": 5})
        self.assertTrue(v["expDropRails"])
        # a supervisor's switch set by hand to off: fixed, published as it runs
        part = srvrestart.supervisor_part({"version": 5}, {"BNE_DROP_RAILS": "off"}, {"BNE_DROP_RAILS": "off"})
        self.assertIn("expDropRails", part["fixed"])
        self.assertFalse(part["values"]["expDropRails"])

    def test_default_on_switches_as_the_mod_holds_them(self):
        # (tq279: the v5 migration; a version-5 file's false kept; experimental.value is the one rule)
        for sid in ("roadSigns", "expDropRails", "expCliffWalls"):
            self.assertIn(sid, experimental.DEFAULT_ON)
            self.assertIs(srvrestart.view({"version": 4, sid: False})[sid], True, sid)
            self.assertIs(srvrestart.view({"version": 5})[sid], True, sid)
            self.assertIs(srvrestart.view({"version": 5, sid: False})[sid], False, sid)
            self.assertIs(srvrestart.view({"version": 5, sid: "maybe"})[sid], True, "the mod's default: " + sid)
        # a default file: nothing looks set by hand; a version-4 file's start view equals the mod's migrated values
        d = {"version": 4, "expDropRails": False}
        env = self.applied(d)
        part = json.loads(env[srvrestart.START_ENV])
        self.assertEqual(part["fixed"], [])
        self.assertTrue(part["values"]["expDropRails"])
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, d)
            v, fixed = srvrestart.start_view(folder, env, square=1.0)
            self.assertEqual(v, srvrestart.view(d, env), "no restart pending")
        # turned off on the page (saved as version 5): pending until the restart, off after it
        off = {"version": 5, "expDropRails": False}
        self.assertNotEqual(srvrestart.view(off)["expDropRails"], part["values"]["expDropRails"])
        env2 = self.applied(off)
        self.assertNotIn("BNE_DROP_RAILS", env2)
        self.assertFalse(json.loads(env2[srvrestart.START_ENV])["values"]["expDropRails"])
        self.assertEqual(json.loads(env2[srvrestart.START_ENV])["fixed"], [])

    def test_values_as_the_server_takes_them(self):
        v = srvrestart.view({"version": 3, "groundGrid": "2", "serverCores": "3", "serverPriority": "normal",
                             "models3dmr": False, "expAiTunnels": True, "roadSigns": True})
        self.assertEqual((v["groundGrid"], v["serverCores"], v["serverPriority"], v["models3dmr"]),
                         ("2", "3", "normal", False))
        self.assertTrue(v["expAiTunnels"] and v["roadSigns"])
        self.assertEqual(srvrestart.view({"serverCores": "7"})["serverCores"], "auto", "not a choice: Auto, as cpupin")
        self.assertEqual(srvrestart.view({"quality": "low"})["groundGrid"], "2", "a file without it: its preset's")
        self.assertEqual(srvrestart.view({"quality": "low", "groundGrid": "1"})["groundGrid"], "1")
        # (road signs before settings version 5: on, the default since then: experimental.value)
        self.assertIs(srvrestart.view({"version": 2, "roadSigns": True})["roadSigns"], True)
        self.assertIs(srvrestart.view({"version": 5, "roadSigns": False})["roadSigns"], False)

    def applied(self, settings, base=None):
        """A supervisor's environment for settings (as launcher.start_server / start.server_env build it)."""
        base = dict(base or {})
        env = dict(base)
        for k, v in experimental.env_for(settings).items():     # (experimental.apply's rule: one set by hand stays)
            env.setdefault(k, v)
        srvrestart.apply_ground(env, settings)
        srvrestart.apply_ground_source(env, settings)
        return srvrestart.supervisor_env(env, settings, base_env=base, times=[100.0, 200.5])

    def test_ground_source(self):
        """The Graphics page's Ground (2026-11-27): generated by default (nothing in the environment: the defaults'
        keys), the photos only from a version-4 file (a version-3 file's expGenGround false was the old default)."""
        self.assertEqual(srvrestart.view({})["groundSource"], "generated")
        for d, want in (({"version": 3, "expGenGround": False}, "generated"),
                        ({"version": 3, "expGenGround": True}, "generated"),
                        ({"version": 3, "groundSource": "photos"}, "generated"),
                        ({"version": 4, "groundSource": "photos"}, "photos"),
                        ({"version": 4, "groundSource": "generated"}, "generated"),
                        ({"version": 4, "groundSource": "other"}, "generated"),
                        ({"version": "x", "groundSource": "photos"}, "generated")):
            with self.subTest(d=d):
                self.assertEqual(srvrestart.view(d)["groundSource"], want)
                env = srvrestart.apply_ground_source({}, d)
                self.assertEqual(env, {"BNE_GEN_GROUND": "off"} if want == "photos" else {})
                self.assertNotIn("BNE_GEN_GROUND", experimental.env_for(d), "no Experimental switch any more")
        self.assertEqual(srvrestart.apply_ground_source({"BNE_GEN_GROUND": "on"}, {"version": 4, "groundSource": "photos"}),
                         {"BNE_GEN_GROUND": "on"}, "set by hand: it wins")
        self.assertEqual(srvrestart.apply_ground_source({"BNE_GEN_GROUND": "off"}, {"version": 4}),
                         {"BNE_GEN_GROUND": "off"}, "set by hand: it wins")
        with tempfile.TemporaryDirectory() as folder:
            d = {"version": 4, "groundSource": "photos"}
            write_settings(folder, d)
            env = self.applied(d)
            self.assertEqual(env["BNE_GEN_GROUND"], "off")
            self.assertEqual(json.loads(env[srvrestart.START_ENV])["fixed"], [])
            v, fixed = srvrestart.start_view(folder, env, square=1.0)
            self.assertEqual((v["groundSource"], fixed), ("photos", []))
            # the player picks Generated while it runs: the one in force is reported (the button offers the restart)
            write_settings(folder, {"version": 4, "groundSource": "generated"})
            self.assertEqual(srvrestart.start_view(folder, env, square=1.0)[0]["groundSource"], "photos")
            self.assertEqual(srvrestart.start_view(folder, {}, square=1.0)[0]["groundSource"], "generated")
        # set by hand (the launcher's own environment, or a dev's BNGE_SERVER_ENV other than the page's): fixed
        part = json.loads(self.applied({"version": 4}, base={"BNE_GEN_GROUND": "off"})[srvrestart.START_ENV])
        self.assertEqual(part["fixed"], ["groundSource"])
        env = {"BNE_GEN_GROUND": "off"}
        srvrestart.supervisor_env(env, {"version": 4}, base_env={})
        self.assertIn("groundSource", json.loads(env[srvrestart.START_ENV])["fixed"])
        env = {"BNE_GEN_GROUND": "on"}
        srvrestart.supervisor_env(env, {"version": 4}, base_env={})
        self.assertNotIn("groundSource", json.loads(env[srvrestart.START_ENV])["fixed"], "the page's own value")

    def test_supervisor_snapshot_types_and_authority(self):
        snapshot = {"values": {"expWinter": 1, "groundSource": "photos", "serverCores": "2"},
                    "fixed": ["expWinter", None, "expWinter", "groundSource", "serverCores", {}, "bogus"]}
        env = {srvrestart.START_ENV: json.dumps(snapshot)}
        view, fixed = srvrestart.start_view(None, env, hand=["bogus", "serverPriority"],
                                            settings={"version": 5, "expWinter": False})
        self.assertIs(view["expWinter"], False, "a number cannot set a switch")
        self.assertEqual((view["groundSource"], view["serverCores"]), ("generated", "auto"))
        self.assertEqual(fixed, ["expWinter", "groundSource", "serverPriority"])

    def test_apply_grid_skips_the_full_switch_snapshot(self):
        with mock.patch.object(srvrestart, "view", side_effect=AssertionError):
            env = {}
            self.assertIs(srvrestart.apply_ground(env, {"quality": "medium"}), env)
            self.assertEqual(env, {srvrestart.GROUND_ENV: "2"})
            self.assertEqual(srvrestart.apply_ground({}, {"quality": "medium", "groundGrid": 2}), {})

    def test_supervisor_part_and_start_view(self):
        with tempfile.TemporaryDirectory() as folder:
            d = {"version": 3, "expAiTunnels": True, "serverCores": "2"}
            write_settings(folder, d)
            env = self.applied(d)
            self.assertEqual(env[srvrestart.ENV], "1")
            self.assertEqual(env[srvrestart.TIMES_ENV], "100.000,200.500")
            part = json.loads(env[srvrestart.START_ENV])
            self.assertEqual(set(part["values"]), set(experimental.IDS), "only what the supervisor applies")
            self.assertTrue(part["values"]["expAiTunnels"])
            self.assertEqual(part["fixed"], [], "nothing set by hand")
            self.assertTrue(srvrestart.restartable(env))
            self.assertFalse(srvrestart.restartable({}))
            # the player changes the file while the server starts: the switches are what the supervisor applied, the
            # server's own settings what it read itself
            write_settings(folder, {"version": 3, "expAiTunnels": False, "serverCores": "4"})
            v, fixed = srvrestart.start_view(folder, env, square=1.0)
            self.assertTrue(v["expAiTunnels"])
            self.assertEqual((v["serverCores"], fixed), ("4", []))
            # a broken or odd hand-over changes nothing it should not
            for bad in ("{broken", json.dumps({"values": {"serverCores": "8", "expAiTunnels": "yes"}, "fixed": [3, "x"]})):
                v, fixed = srvrestart.start_view(folder, {srvrestart.START_ENV: bad})
                self.assertEqual((v["serverCores"], v["expAiTunnels"], fixed), ("4", False, []), bad)

    def test_ground_grid_is_what_is_in_force(self):
        """Codex 2026-11-15: start.py never applied Ground grid, yet the hello reported the file's 2 m as active (the
        button then went away with the server still on 1 m). The value is the server's own square now."""
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, {"version": 3, "groundGrid": "2"})
            v, _ = srvrestart.start_view(folder, {}, square=1.0)
            self.assertEqual(v["groundGrid"], "1", "the square in force, not the file's wish")
            v, _ = srvrestart.start_view(folder, {}, square=2.0)
            self.assertEqual(v["groundGrid"], "2")
        self.assertEqual(srvrestart.apply_ground({}, {"groundGrid": "2"}), {srvrestart.GROUND_ENV: "2"})
        self.assertEqual(srvrestart.apply_ground({}, {"groundGrid": "1"}), {})
        self.assertEqual(srvrestart.apply_ground({srvrestart.GROUND_ENV: "1"}, {"groundGrid": "2"}),
                         {srvrestart.GROUND_ENV: "1"}, "set by hand: it wins")

    def test_set_by_hand_is_fixed(self):
        d = {"version": 3, "groundGrid": "2"}
        part = json.loads(self.applied(d, base={"BNE_AI_TUNNELS": "on", srvrestart.GROUND_ENV: "1"})[srvrestart.START_ENV])
        self.assertEqual(set(part["fixed"]), {"expAiTunnels", "groundGrid"}, "the page cannot change these")
        # a dev's BNGE_SERVER_ENV override after the switches: not what the file asks for, fixed too
        env = {"BNE_CATENARY": "1"}
        srvrestart.supervisor_env(env, {"version": 3}, base_env={})
        self.assertIn("expCatenary", json.loads(env[srvrestart.START_ENV])["fixed"])
        # (Codex round 2) a dev's BNGE_SERVER_ENV="BNGE_GROUND_SQUARE=2" over the page's 1 m: fixed, never offered;
        # the same square as the page's, or the page's own: not fixed
        for square, grid, want in (("2", "1", True), ("2.0", "1", True), ("1", "2", True), ("2", "2", False),
                                   ("", "1", False), ("1", "1", False)):
            env = {srvrestart.GROUND_ENV: square} if square else {}
            srvrestart.supervisor_env(env, {"version": 3, "groundGrid": grid}, base_env={})
            self.assertEqual("groundGrid" in json.loads(env[srvrestart.START_ENV])["fixed"], want, (square, grid))
        with tempfile.TemporaryDirectory() as folder:
            _v, fixed = srvrestart.start_view(folder, {srvrestart.START_ENV: json.dumps(part)}, hand=["serverCores"])
            self.assertEqual(fixed, ["expAiTunnels", "groundGrid", "serverCores"])

    def test_values_match_the_mod_schema(self):
        # (the mod compares them with its settings as they are: srvrestart.lua pending; settings.lua SCHEMA's values)
        lua = (ROOT / "mod" / "beamng_earth" / "lua" / "ge" / "extensions" / "beamngEarth" / "settings.lua").read_text()
        for k in srvrestart.view({}):
            self.assertIn(f"{k} = {{", lua, f"{k}: a setting of the mod's SCHEMA")


class LimiterTest(unittest.TestCase):
    def test_at_most_in_a_window(self):
        lim = srvrestart.Limiter(most=3, window_s=600)
        self.assertEqual([lim.allow(t) for t in (0, 10, 20, 30)], [True, True, True, False])
        self.assertFalse(lim.allow(599))
        self.assertTrue(lim.allow(601), "the first one is out of the window again")

    def test_server_side_budget(self):
        """Codex 2026-11-15: six requests in ten minutes used up the supervisor's five restarts and the sixth left the
        player with a stopped server. The server now knows the supervisor's restarts and refuses instead."""
        sup = srvrestart.Limiter()
        env = {}
        now = 1_000_000.0
        for i in range(srvrestart.MAX_RESTARTS):
            env[srvrestart.TIMES_ENV] = ",".join(f"{t:.3f}" for t in sup.times)
            self.assertIsNone(srvrestart.budget_refusal(env, now + i), f"restart {i + 1}: allowed")
            self.assertTrue(sup.allow(now + i + 0.5), "and the supervisor, a moment later, honours it")
        env[srvrestart.TIMES_ENV] = ",".join(f"{t:.3f}" for t in sup.times)
        why = srvrestart.budget_refusal(env, now + 10)
        self.assertIn("try again in 10 min", why, "the sixth: refused by the server, which keeps running")
        self.assertFalse(sup.would_allow(now + 10))
        self.assertIsNone(srvrestart.budget_refusal(env, now + srvrestart.WINDOW_S + 1), "later: allowed again")
        self.assertIsNone(srvrestart.budget_refusal({srvrestart.TIMES_ENV: "x,,nan"}, now), "garbage: no times")
        self.assertIsNone(srvrestart.budget_refusal({}, now))

    def test_wait_uses_expiry_order_without_changing_history(self):
        lim = srvrestart.Limiter(most=2, window_s=10, times=[16, 3, 14, 15, 15.0])
        self.assertEqual(lim.wait_s(20), 5.0)
        self.assertIs(type(lim.wait_s(20)), float, "the second tied timestamp expires last")
        self.assertFalse(lim.would_allow(20))
        self.assertEqual(lim.times, [16, 3, 14, 15, 15.0])
        self.assertFalse(lim.allow(20))
        self.assertEqual(lim.times, [16, 14, 15, 15.0])
        self.assertTrue(lim.allow(25))
        self.assertEqual(lim.times, [16, 25])

    def test_history_preserves_float_grammar_and_exact_boundary(self):
        env = {srvrestart.TIMES_ENV: "nan,?, 1_0 ,1e1,+10.0,10.,10"}
        self.assertEqual(srvrestart.Limiter.from_env(env).times, [10.0] * 5)
        self.assertIn("try again in 1 min", srvrestart.budget_refusal(env, 609.999))
        self.assertIsNone(srvrestart.budget_refusal(env, 610))

    def test_only_the_restart_code(self):
        self.assertTrue(srvrestart.wants_restart(srvrestart.EXIT_CODE))
        for code in (0, 1, 2, 120, -9, -15, None, 3221225477):
            self.assertFalse(srvrestart.wants_restart(code), code)


class FinishTest(unittest.TestCase):
    def test_clean_exit_in_a_child(self):
        """finish(): the worker processes ended, the exit handlers run, the restart's exit code."""
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "child.py")
            mark = os.path.join(tmp, "atexit.txt")
            pidf = os.path.join(tmp, "worker.pid")
            with open(script, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(f"""
                    import atexit, multiprocessing, sys, threading, time
                    sys.path.insert(0, {str(SERVER)!r})
                    import srvrestart

                    def worker():
                        time.sleep(60)

                    def hang():          # (a thread pool's job in flight: not waited for)
                        time.sleep(60)

                    if __name__ == "__main__":
                        p = multiprocessing.get_context("spawn").Process(target=worker)
                        p.start()
                        open({pidf!r}, "w").write(str(p.pid))
                        atexit.register(lambda: open({mark!r}, "w").write("ran"))
                        threading.Thread(target=hang).start()       # (not a daemon)
                        srvrestart.finish(None)
                """))
            t0 = time.monotonic()
            r = subprocess.run([sys.executable, "-I", script], capture_output=True, timeout=60)
            self.assertEqual(r.returncode, srvrestart.EXIT_CODE, r.stderr.decode(errors="replace"))
            self.assertLess(time.monotonic() - t0, 30, "the hanging thread was not waited for")
            with open(mark, encoding="utf-8") as f:
                self.assertEqual(f.read(), "ran", "the exit handlers ran")
            with open(pidf, encoding="utf-8") as f:
                pid = int(f.read())
            gone = False
            for _ in range(50):
                try:
                    os.kill(pid, 0)
                except OSError:
                    gone = True
                    break
                time.sleep(0.1)
            self.assertTrue(gone, "the worker process ended with it")


class ServerSideTest(unittest.TestCase):
    """earthd's request handling and serve() (no pools, no game)."""

    @classmethod
    def setUpClass(cls):
        import earthd
        cls.earthd = earthd

    def bare_server(self):
        s = self.earthd.Server.__new__(self.earthd.Server)
        s.restartable, s.stop_future, s.restart_wanted, s.restart_key = False, None, False, "ab" * 16
        return s

    def test_refusals(self):
        s = self.bare_server()
        game = types.SimpleNamespace()
        game.lease = types.SimpleNamespace(connection=game)
        ok = {"key": "ab" * 16}
        self.assertIn("not started by the BeamNG.Earth app", s.restart_refusal(game, ok))
        s.restartable = True
        self.assertIn("still starting", s.restart_refusal(game, ok), "not serving yet")
        s.stop_future = object()
        with mock.patch.dict(os.environ, {srvrestart.TIMES_ENV: ""}):
            self.assertIsNone(s.restart_refusal(game, ok))
            # (Codex 2026-11-15: any local client could stop the server) no hello on the connection, another
            # connection's lease, no key or a wrong one: refused before anything is answered yes
            self.assertIn("no hello", s.restart_refusal(types.SimpleNamespace(lease=None), ok))
            other = types.SimpleNamespace(lease=game.lease)
            self.assertIn("no hello", s.restart_refusal(other, ok))
            for bad in ({}, {"key": "cd" * 16}, {"key": 5}, {"key": ""}):
                self.assertIn("restart key", s.restart_refusal(game, bad), bad)
            s.restart_key = None
            self.assertIn("restart key", s.restart_refusal(game, ok), "no key written: nobody can ask")
            s.restart_key = "ab" * 16
        times = ",".join(str(time.time() - i) for i in range(srvrestart.MAX_RESTARTS))
        with mock.patch.dict(os.environ, {srvrestart.TIMES_ENV: times}):
            self.assertIn("try again in", s.restart_refusal(game, ok), "the supervisor's limit: refused, not stopped")

    def test_key_file(self):
        with tempfile.TemporaryDirectory() as root:
            k1 = srvrestart.write_key(os.path.join(root, "temp", "beamngEarth"))
            path = os.path.join(root, "temp", "beamngEarth", srvrestart.KEY_FILE)
            with open(path, encoding="ascii") as f:
                self.assertEqual(f.read(), k1)
            if os.name == "posix":
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600, "private to the user")
            k2 = srvrestart.write_key(os.path.join(root, "temp", "beamngEarth"))
            self.assertNotEqual(k1, k2, "a fresh key every start")
            self.assertTrue(srvrestart.key_ok(k2, k2 + "\n") and not srvrestart.key_ok(k2, k1))
            blocker = os.path.join(root, "file")
            open(blocker, "w").close()
            self.assertIsNone(srvrestart.write_key(os.path.join(blocker, "sub")), "cannot write: None")

    def test_request_then_serve_returns_with_connections_closed(self):
        earthd = self.earthd
        s = self.bare_server()
        s.restartable = True
        closed = []
        s.connections = [types.SimpleNamespace(abort_stream=lambda why: closed.append(why))]
        restart = []

        async def run():
            srv = await protocol.start_server(lambda r, w: None, "127.0.0.1", 0)
            task = asyncio.ensure_future(earthd.serve(srv, s, restart))
            await asyncio.sleep(0.05)
            self.assertIsNotNone(s.stop_future, "serving: a stop to wait on")
            s.request_restart(delay_s=0.05)
            s.request_restart(delay_s=0.05)         # (twice: the same restart)
            self.assertFalse(task.done(), "the answer goes out before the stop")
            await asyncio.wait_for(task, 5)
            return srv
        with mock.patch.object(earthd.srvrestartmod, "finish_soon") as guard:
            srv = asyncio.run(run())
        self.assertEqual(restart, [True])
        self.assertEqual(closed, ["the world server restarts"])
        self.assertFalse(srv.is_serving())
        guard.assert_called_once()

    def test_serve_without_a_restart_is_cancelled_as_before(self):
        earthd = self.earthd
        s = self.bare_server()
        s.connections = set()
        restart = []

        async def run():
            srv = await protocol.start_server(lambda r, w: None, "127.0.0.1", 0)
            task = asyncio.ensure_future(earthd.serve(srv, s, restart))
            await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        with mock.patch.object(earthd.srvrestartmod, "finish_soon") as guard:
            asyncio.run(run())
        self.assertEqual(restart, [])
        guard.assert_not_called()


import test_server  # noqa: E402
from netclient import Client  # noqa: E402


class SessionTest(test_server.ServerHarness):
    """In a session: hello names the start-time values and the supervisor; the request's answers."""

    def test_hello_and_request(self):
        self.server.start_settings = srvrestart.view({"version": 3, "expDropRails": True})
        self.server.start_fixed = ["serverCores"]
        self.server.restartable = True
        key = self.server.restart_key = srvrestart.write_key(self.server.root)
        self.assertTrue(os.path.isfile(os.path.join(self.server.root, srvrestart.KEY_FILE)))
        self.c.send({"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0"})
        m, _ = self.c.until(lambda m: m["type"] == "hello", 10)
        self.assertIs(m["restartable"], True)
        self.assertIs(m["startSettings"]["expDropRails"], True)
        self.assertEqual(m["startSettings"]["groundGrid"], "1")
        self.assertEqual(m["startFixed"], ["serverCores"])
        self.c.send({"type": "server_restart", "key": key})
        m, _ = self.c.until(lambda m: m["type"] == "server_restart", 10)
        self.assertEqual((m["ok"], "still starting" in m["error"]), (False, True), "not serving yet: refused")

        async def serving():
            self.server.stop_future = asyncio.get_running_loop().create_future()
        asyncio.run_coroutine_threadsafe(serving(), self.loop).result(5)
        # (Codex 2026-11-15) a stray local client: without a hello, or with one but without the key, refused and the
        # server keeps serving
        stray = Client(protocol.listen_port(self.srv))
        try:
            stray.send({"type": "server_restart", "key": key})
            m, _ = stray.until(lambda m: m["type"] == "server_restart", 10)
            self.assertFalse(m["ok"])
            self.assertIn("no hello", m["error"])
            stray.send({"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0"})
            stray.until(lambda m: m["type"] == "hello", 10)
            stray.send({"type": "server_restart", "key": "0" * 32})
            m, _ = stray.until(lambda m: m["type"] == "server_restart", 10)
            self.assertFalse(m["ok"])
            self.assertIn("restart key", m["error"])
        finally:
            stray.close()
        self.assertFalse(self.server.stop_future.done() or self.server.restart_wanted, "still serving")
        self.c.send({"type": "server_restart", "key": key})
        m, _ = self.c.until(lambda m: m["type"] == "server_restart", 10)
        self.assertEqual(m, {"type": "server_restart", "ok": True}, "the answer first ...")
        end = time.monotonic() + 5
        while not self.server.stop_future.done() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.server.stop_future.result(), "restart", "... then the stop")


class FakeProc:
    """A process that exits with `code` after `polls` polls (None: runs until killed)."""
    n = 0

    def __init__(self, code, polls=1):
        FakeProc.n += 1
        self.pid, self.code, self.polls, self.returncode = 40000 + FakeProc.n, code, polls, None

    def poll(self):
        if self.returncode is None and self.code is not None:
            self.polls -= 1
            if self.polls < 0:
                self.returncode = self.code
        return self.returncode

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("server", timeout)
        self.returncode = self.code
        return self.code

    def kill(self):
        self.returncode = -9


class LauncherTest(unittest.TestCase):
    def setUp(self):
        import launcher
        self.launcher = launcher
        for name in ("row", "problem", "say"):
            p = mock.patch.object(launcher, name)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(launcher, "server_port_busy", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(launcher.os, "killpg", create=True)
        self.killpg = p.start()
        self.addCleanup(p.stop)

    def server(self, codes):
        procs = [FakeProc(c) for c in codes]
        made = []

        def start():
            made.append(procs[len(made)])
            return made[-1]
        return self.launcher.RestartingServer(start, 47613, None), made

    def test_restarts_on_the_code_only(self):
        rs, made = self.server([srvrestart.EXIT_CODE, None])
        self.assertIsNone(rs.poll())
        self.assertIsNone(rs.poll(), "exited asking: started again, still running")
        self.assertEqual(len(made), 2)
        self.assertIs(rs.proc, made[1])
        self.assertEqual(rs.pid, made[1].pid)
        if not self.launcher.IS_WIN:
            self.killpg.assert_not_called()     # (no sweep after the reap: tq259 round 7, design review r259g F4)
        rs, made = self.server([1])
        rs.poll()
        self.assertEqual(rs.poll(), 1, "a crash is the end, as before")
        self.assertEqual(len(made), 1)

    def test_never_while_stopping(self):
        rs, made = self.server([srvrestart.EXIT_CODE, None])
        with mock.patch.object(self.launcher.subprocess, "run"):
            self.launcher.stop_server(rs)
        self.assertTrue(rs.stopping)
        made[0].poll()
        self.assertEqual(rs.poll(), srvrestart.EXIT_CODE, "stopping: its exit is the end")
        self.assertEqual(len(made), 1)

    def test_wait_follows_restarts(self):
        rs, made = self.server([srvrestart.EXIT_CODE, srvrestart.EXIT_CODE, 0])
        self.assertEqual(rs.wait(), 0)
        self.assertEqual(len(made), 3)

    def test_rate_limited(self):
        rs, made = self.server([srvrestart.EXIT_CODE] * (srvrestart.MAX_RESTARTS + 2))
        self.assertEqual(rs.wait(), srvrestart.EXIT_CODE, "too many: it stays stopped")
        self.assertEqual(len(made), srvrestart.MAX_RESTARTS + 1)
        self.launcher.problem.assert_called_once()

    def test_a_restart_reads_the_settings_again(self):
        launcher = self.launcher
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, {"version": 3})
            envs = []

            def popen(cmd, **kw):
                envs.append(kw["env"])
                return FakeProc(srvrestart.EXIT_CODE if len(envs) == 1 else None)
            with mock.patch.object(launcher.subprocess, "Popen", side_effect=popen), \
                    mock.patch.object(launcher.threading, "Thread"), \
                    mock.patch.dict(os.environ, {}, clear=False):
                for k in [k for k in os.environ if k.startswith("BNE_")]:
                    os.environ.pop(k)
                lim = srvrestart.Limiter()
                rs = launcher.RestartingServer(
                    lambda: launcher.start_server(folder, [], os.path.join(folder, "server.log"),
                                                  restart_times=lim.times), 47613, None, limiter=lim)
                write_settings(folder, {"version": 3, "expAiTunnels": True})     # (changed in the game meanwhile)
                rs.poll()
                rs.poll()
        self.assertEqual(len(envs), 2)
        self.assertNotIn("BNE_AI_TUNNELS", envs[0])
        self.assertEqual(envs[1].get("BNE_AI_TUNNELS"), "on", "the new switch in the restarted server")
        for env in envs:
            self.assertEqual(env[srvrestart.ENV], "1")
        self.assertFalse(json.loads(envs[0][srvrestart.START_ENV])["values"]["expAiTunnels"])
        self.assertTrue(json.loads(envs[1][srvrestart.START_ENV])["values"]["expAiTunnels"])
        self.assertEqual(envs[0][srvrestart.TIMES_ENV], "", "the first start: no restarts yet")
        self.assertEqual(len(envs[1][srvrestart.TIMES_ENV].split(",")), 1, "the restarted server knows of one")


class LauncherServerEnvTest(unittest.TestCase):
    def test_server_env_ground_override_is_fixed(self):
        """Codex round 2: the launcher's BNGE_SERVER_ENV square over the page's Ground grid is reported fixed."""
        import launcher
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, {"version": 3, "groundGrid": "1"})
            for server_env, want in (("BNGE_GROUND_SQUARE=2", True), ("", False)):
                with mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                        mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                        mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": server_env}, clear=False):
                    os.environ.pop(srvrestart.GROUND_ENV, None)
                    launcher.start_server(folder, [], os.path.join(folder, "server.log"))
                env = popen.call_args.kwargs["env"]
                self.assertEqual(env.get(srvrestart.GROUND_ENV), "2" if want else None)
                self.assertEqual("groundGrid" in json.loads(env[srvrestart.START_ENV])["fixed"], want, server_env)


class SettingsReadOnceTest(unittest.TestCase):
    """tq259 (Codex r259b P2, carried from dev): a supervisor reads the settings file once per start; the server's
    environment and START_ENV (the restart page's start view) are of that one read even when the file is saved
    between what used to be separate reads."""
    A = {"version": 4, "expAiTunnels": True, "groundGrid": "2", "groundSource": "photos"}
    B = {"version": 4}

    def reads(self):
        """experimental.read_settings: A first, B after (the game saved the page meanwhile); cpupin's reader counted."""
        import cpupin
        got = []

        def read(user_dir):
            got.append("experimental")
            return dict(self.A if len(got) == 1 else self.B)

        def other(user_dir):
            got.append("cpupin")
            return dict(self.B)
        return got, [mock.patch.object(experimental, "read_settings", side_effect=read),
                     mock.patch.object(cpupin, "settings_file", side_effect=other)]

    def check(self, env, got):
        self.assertEqual(got, ["experimental"], "one read")
        part = json.loads(env[srvrestart.START_ENV])
        self.assertEqual(env.get("BNE_AI_TUNNELS"), "on")
        self.assertTrue(part["values"]["expAiTunnels"], "START_ENV of the same read")
        self.assertEqual(env.get(srvrestart.GROUND_ENV), "2")
        self.assertEqual(env.get(srvrestart.GEN_GROUND_ENV), "off")
        self.assertEqual(part["fixed"], [], "nothing looks set by hand")

    def test_launcher_start_server(self):
        import launcher
        got, ps = self.reads()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": ""}, clear=False):
            for k in [k for k in os.environ if k.startswith("BNE_")] + [srvrestart.GROUND_ENV]:
                os.environ.pop(k, None)
            for p in ps:
                p.start()
            try:
                launcher.start_server(folder, [], os.path.join(folder, "server.log"))
            finally:
                for p in reversed(ps):
                    p.stop()
        self.check(popen.call_args.kwargs["env"], got)

    def test_start_py_server_env(self):
        import start
        got, ps = self.reads()
        with tempfile.TemporaryDirectory() as folder:
            for p in ps:
                p.start()
            try:
                env, ids = start.server_env(folder, {"PATH": "x"})
            finally:
                for p in reversed(ps):
                    p.stop()
        self.check(env, got)
        self.assertEqual(ids, ["roadSigns", "expDropRails", "expCliffWalls", "expAiTunnels", "expWinter", "expWetRoads",
                               "expLeafCycle", "expLocalSnow", "expLocalRoadState"])   # (a version-4 file: the
        # default-on switches on, tq279; the weather ones too, commit 2)

    def raising_reads(self):
        """experimental.read_settings raises first (RecursionError: a deeply nested file), A after (the page saved)."""
        import cpupin
        got = []

        def read(user_dir):
            got.append("experimental")
            if len(got) == 1:
                raise RecursionError("maximum recursion depth exceeded")
            return dict(self.A)

        def other(user_dir):
            got.append("cpupin")
            return dict(self.A)
        return got, [mock.patch.object(experimental, "read_settings", side_effect=read),
                     mock.patch.object(cpupin, "settings_file", side_effect=other)]

    def check_defaults(self, env, got):
        """tq259 round 4 (Codex r259c #3): a start read that raises is the defaults' snapshot ({}), never a None that
        let each helper read a newer file; START_ENV (the restart page, the cliff workers) is of the same {}."""
        self.assertEqual(got, ["experimental"], "one read, no helper's own")
        self.assertNotIn("BNE_AI_TUNNELS", env)
        self.assertNotIn(srvrestart.GROUND_ENV, env)
        self.assertNotIn(srvrestart.GEN_GROUND_ENV, env)
        part = json.loads(env[srvrestart.START_ENV])
        self.assertFalse(part["values"].get("expAiTunnels"), "START_ENV of the same {} (not the later file)")
        for sid, feature_env, _n in experimental.FEATURES:     # (the default-on switches: the defaults' on-values)
            if sid in experimental.DEFAULT_ON:
                self.assertTrue(part["values"][sid], sid)
                self.assertTrue(all(env.get(k) == v for k, v in feature_env.items()), sid)

    def test_launcher_start_server_reader_raising(self):
        import launcher
        got, ps = self.raising_reads()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": ""}, clear=False):
            for k in [k for k in os.environ if k.startswith("BNE_")] + [srvrestart.GROUND_ENV]:
                os.environ.pop(k, None)
            for p in ps:
                p.start()
            try:
                launcher.start_server(folder, [], os.path.join(folder, "server.log"))
            finally:
                for p in reversed(ps):
                    p.stop()
        self.check_defaults(popen.call_args.kwargs["env"], got)

    def test_start_py_server_env_reader_raising(self):
        import start
        got, ps = self.raising_reads()
        with tempfile.TemporaryDirectory() as folder:
            for p in ps:
                p.start()
            try:
                env, ids = start.server_env(folder, {"PATH": "x"})
            finally:
                for p in reversed(ps):
                    p.stop()
        self.check_defaults(env, got)
        self.assertEqual(ids, sorted(experimental.DEFAULT_ON, key=experimental.IDS.index), "the defaults' ids")

    def test_deeply_nested_file_is_unreadable_not_raising(self):
        import cpupin
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "settings"))
            with open(os.path.join(folder, "settings", "beamngEarth.json"), "w", encoding="utf-8") as f:
                f.write("[" * 200000)
            self.assertEqual(experimental.read_settings(folder), {})
            self.assertEqual(cpupin.settings_file(folder), {})

    def test_earthd_start_read_raising_keeps_the_defaults_snapshot(self):
        """The server's own start read (earthd.start_cores): raising leaves settings_file {} (start_view then shows
        what the split saw, the defaults, not a newer file)."""
        import argparse
        import earthd
        args = argparse.Namespace(max_ram_gb=None, user_dir=None, nice=earthd.NICE, pin="off")
        with mock.patch.object(earthd.cpupin, "settings_file", side_effect=RecursionError("deep")), \
                mock.patch.dict(os.environ, {}, clear=False):
            earthd.start_cores(args)
        self.assertEqual(args.settings_file, {})
        self.assertIsInstance(args.settings_error, RecursionError)
        with mock.patch.object(experimental, "read_settings", side_effect=AssertionError("read again")):
            values, _fixed = srvrestart.start_view(None, environ={}, settings=args.settings_file)
        # (no supervisor's view here: the switches as the empty environment runs them, all off, Codex r277 #5)
        self.assertEqual(values, srvrestart.view({}, {}) | {"groundSource": values["groundSource"]}
                         | {sid: False for sid in experimental.IDS},
                         "the defaults' view")


class OneViewPerStartTest(unittest.TestCase):
    """tq259 round 5 (Codex r259d #3): the supervisor's one settings read is passed to the server it starts
    (cpupin.SNAPSHOT_ENV), {} of a failed read included, and the server applies it with no read of its own: a file saved
    between the two reads gave one start the 2 m ground of one view and the Performance cores of the next."""
    A = {"version": 4, "groundGrid": "2", "serverCoreClass": "auto", "expAiTunnels": True}
    B = {"version": 4, "groundGrid": "1", "serverCoreClass": "performance"}

    def supervisor_env(self, kind, first):
        """The env a supervisor (kind "launcher" / "start") builds when its read returns first (an exception raised)."""
        def read(user_dir):
            if isinstance(first, BaseException):
                raise first
            return dict(first)
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(experimental, "read_settings", side_effect=read):
            if kind == "start":
                import start
                return start.server_env(folder, {"PATH": "x"})[0]
            import launcher
            with mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                    mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                    mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": ""}, clear=False):
                for k in [k for k in os.environ if k.startswith("BNE_")] + [srvrestart.GROUND_ENV]:
                    os.environ.pop(k, None)
                launcher.start_server(folder, [], os.path.join(folder, "server.log"))
            return popen.call_args.kwargs["env"]

    def server_start(self, env):
        """earthd.start_cores in a process of env, the file now B (saved after the supervisor read it)."""
        import argparse
        import cpupin
        import earthd
        args = argparse.Namespace(max_ram_gb=None, user_dir="/nowhere", nice=earthd.NICE, pin="off")
        reads = []
        with mock.patch.dict(os.environ, {cpupin.SNAPSHOT_ENV: env[cpupin.SNAPSHOT_ENV]} if cpupin.SNAPSHOT_ENV in env
                             else {}, clear=False), \
                mock.patch.object(cpupin, "settings_file", side_effect=lambda u: reads.append(u) or dict(self.B)), \
                mock.patch.object(cpupin, "apply_player_settings", side_effect=lambda u, n, dn, d=None: (n, [])):
            if cpupin.SNAPSHOT_ENV not in env:
                os.environ.pop(cpupin.SNAPSHOT_ENV, None)
            earthd.start_cores(args)
            left = os.environ.get(cpupin.SNAPSHOT_ENV)
        return args.settings_file, reads, left

    def test_both_supervisors_pass_their_read(self):
        import cpupin
        for kind in ("launcher", "start"):
            with self.subTest(kind=kind):
                env = self.supervisor_env(kind, self.A)
                self.assertEqual(json.loads(env[cpupin.SNAPSHOT_ENV]), self.A)
                self.assertEqual(env.get(srvrestart.GROUND_ENV), "2")
                got, reads, left = self.server_start(env)
                self.assertEqual(got, self.A, "the server applies the supervisor's view, not the newer file")
                self.assertEqual(reads, [], "no read of its own")
                self.assertIsNone(left, "the snapshot is this start's alone (not inherited by its children)")

    def test_a_failed_read_passes_the_defaults(self):
        import cpupin
        for kind in ("launcher", "start"):
            with self.subTest(kind=kind):
                env = self.supervisor_env(kind, RecursionError("deep"))
                self.assertEqual(env[cpupin.SNAPSHOT_ENV], "{}")
                got, reads, _ = self.server_start(env)
                self.assertEqual((got, reads), ({}, []), "the supervisor's {} too, never a read of the newer file")

    def test_a_file_too_large_is_the_defaults_on_both_sides(self):
        import cpupin
        big = dict(self.A, junk="x" * (cpupin.SNAPSHOT_MAX + 1))
        for kind in ("launcher", "start"):
            with self.subTest(kind=kind):
                env = self.supervisor_env(kind, big)
                self.assertEqual(env[cpupin.SNAPSHOT_ENV], "{}")
                self.assertNotIn(srvrestart.GROUND_ENV, env, "the supervisor applied the same {}")
                self.assertEqual(self.server_start(env)[:2], ({}, []))

    def test_no_supervisor_reads_the_file(self):
        got, reads, _ = self.server_start({})
        self.assertEqual(got, self.B)
        self.assertEqual(reads, ["/nowhere"])

    def test_snapshot_parsing(self):
        import cpupin
        import launcher
        self.assertEqual(launcher.SNAPSHOT_ENV, cpupin.SNAPSHOT_ENV)
        for text, want in (("{}", {}), ('{"a":1}', {"a": 1}), ("[1]", {}), ("nope", {}), ("[" * 100000, {})):
            self.assertEqual(cpupin.start_snapshot({cpupin.SNAPSHOT_ENV: text}), want, text[:10])
        self.assertIsNone(cpupin.start_snapshot({}))
        self.assertEqual(cpupin.snapshot_text(None), ("{}", False))


class Round6OneViewTest(unittest.TestCase):
    """tq259 round 6 (Codex r259e-ecore #2): every consumer of a start's settings, the cliff choice on both sides
    included, is derived from the start's ONE read; a published value that does not parse is the defaults, never the
    file read again; the reader locates the file by either casing but never reopens the other after a failed read."""
    A = {"version": 4, "naturalCliffs": False, "cliffRoadCuts": False}     # the read the start took (cliffs off)
    B = {"version": 4}                                                    # saved later (defaults: cliffs on)

    def reads(self):
        got = []

        def read(user_dir):
            got.append(user_dir)
            return dict(self.A if len(got) == 1 else self.B)
        return got, read

    def cliff_prep(self):
        """Patches around cliffstock.prepare_enabled: the native module and the asset work faked; the choice its
        texture step would act on recorded (clifftextures.prepare is only reached for an enabled choice)."""
        import cliffsettings
        import cliffstock
        import clifftextures
        import modtextures
        seen = []

        def textures(user_dir, env, diagnostic=print):
            seen.append(cliffsettings.CliffSettings.from_env(dict(env, BNGE_USER_DIR=str(user_dir))))
        return seen, [mock.patch.object(modtextures, "native"),
                      mock.patch.object(clifftextures, "prepare", side_effect=textures),
                      mock.patch.object(cliffstock, "prepare"), mock.patch.object(cliffstock, "prepare_ground"),
                      mock.patch.object(cliffstock, "prepare_models")]

    def run_patched(self, patches, fn):
        for p in patches:
            p.start()
        try:
            return fn()
        finally:
            for p in reversed(patches):
                p.stop()

    def test_launcher_cliff_prep_uses_the_start_read_without_restart(self):
        import launcher
        got, read = self.reads()
        seen, ps = self.cliff_prep()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "row"), mock.patch.object(launcher, "pick_cache_dir", return_value=folder), \
                mock.patch.object(launcher, "game_install_dir", return_value=None), \
                mock.patch.object(experimental, "read_settings", side_effect=read), \
                mock.patch.object(srvrestart, "supervisor_env", side_effect=RuntimeError("no restart")), \
                mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "", "BNE_CLIFFS": "on"}, clear=False):
            os.environ.pop(srvrestart.START_ENV, None)
            self.run_patched(ps, lambda: launcher.start_server(folder, [], os.path.join(folder, "server.log")))
        env = popen.call_args.kwargs["env"]
        self.assertEqual(len(got), 1, "one read")
        self.assertEqual(seen, [], "the cliffs are off in the start's read; the newer file never decides")
        import cliffsettings
        self.assertFalse(cliffsettings.CliffSettings.from_env(env).enabled)

    def test_start_py_cliff_prep_uses_the_start_read_without_restart(self):
        import start
        got, read = self.reads()
        seen, ps = self.cliff_prep()
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(start.install, "say"), \
                mock.patch.object(start, "server_log_path", return_value=None), \
                mock.patch.object(experimental, "read_settings", side_effect=read), \
                mock.patch.object(srvrestart, "supervisor_env", side_effect=RuntimeError("no restart")):
            envs = []
            self.run_patched(ps, lambda: start.run_restarting(["x"], folder, {"PATH": "x", "BNE_CLIFFS": "on"},
                                                              run=lambda c, p, e: envs.append(e) or 0))
        self.assertEqual(len(got), 1, "one read")
        self.assertEqual(seen, [], "the cliffs are off in the start's read")

    def test_server_cliff_choice_is_the_start_dict_and_published(self):
        import cliffsettings
        reads = []
        with mock.patch.dict(os.environ, {"BNE_CLIFFS": "1"}, clear=False), \
                mock.patch.object(experimental, "read_settings", side_effect=lambda u: reads.append(u) or dict(self.B)), \
                mock.patch.object(cliffsettings, "SETTINGS"):
            for k in (srvrestart.START_ENV, cliffsettings.CHOICES_ENV):
                os.environ.pop(k, None)
            cliffsettings.capture_startup(settings=dict(self.A))
            self.assertFalse(cliffsettings.SETTINGS.enabled, "the start's dict, not the newer file")
            worker = cliffsettings.CliffSettings.from_env(dict(os.environ))
            self.assertEqual(worker, cliffsettings.SETTINGS, "a worker sees the published choice")
            self.assertIn(cliffsettings.CHOICES_ENV, os.environ)
        self.assertEqual(reads, [], "no read")

    def test_unparseable_published_values_are_the_defaults_never_the_file(self):
        import cliffsettings
        with mock.patch.object(experimental, "read_settings", side_effect=AssertionError("read")):
            for env in ({srvrestart.START_ENV: "junk"}, {srvrestart.START_ENV: "[1]"}, {srvrestart.START_ENV: "{}"},
                        {cliffsettings.CHOICES_ENV: "junk"}, {cliffsettings.CHOICES_ENV: "[1]"},
                        {cliffsettings.CHOICES_ENV: "junk", srvrestart.START_ENV: json.dumps({"values": self.A})}):
                with self.subTest(env=env):
                    got = cliffsettings.CliffSettings.from_env(dict(env, BNE_CLIFFS="1"))
                    self.assertEqual(got, cliffsettings.CliffSettings.from_env({"BNE_CLIFFS": "1"}, {}))

    def test_earthd_freezes_the_cliffs_from_its_one_read(self):
        import inspect
        import earthd
        self.assertIn("capture_startup(settings=args.settings_file)", inspect.getsource(earthd.run))

    def test_reader_never_reopens_the_other_casing_after_a_failed_read(self):
        import cpupin
        for reader in (experimental.read_settings, cpupin.settings_file):
            with self.subTest(reader=reader.__module__), tempfile.TemporaryDirectory() as folder:
                os.makedirs(os.path.join(folder, "settings"))
                main = os.path.join(folder, "settings", "beamngEarth.json")
                lower = os.path.join(folder, "settings", "beamngearth.json")
                with open(lower, "w", encoding="utf-8") as f:
                    json.dump({"serverCores": "2"}, f)
                self.assertEqual(reader(folder), {"serverCores": "2"}, "found by the other casing")
                with open(main, "w", encoding="utf-8") as f:
                    f.write("{half")
                self.assertEqual(reader(folder), {}, "a located file that does not parse: {}, not the other one")
                os.remove(main)
                os.mkdir(main)
                self.assertEqual(reader(folder), {}, "located but unreadable: {}")


class Round6ProfileTest(unittest.TestCase):
    """tq259 round 6 (Codex r259e #3, #4): the folder a server start reads its settings from is the folder the server
    serves (a forwarded --user-dir in any form argparse takes, a relative one resolved once against the supervisor's
    cwd), on every spawn path (the launcher's first start and restarts: start_server; start.py: server_command), and
    the launcher's own variables are set after BNGE_SERVER_ENV, which cannot replace them."""
    A = {"version": 4, "serverCores": "2"}
    B = {"version": 4, "serverCores": "4"}

    def spawn(self, a_dir, extra, server_env=""):
        """launcher.start_server with the process faked: (cmd, env, the folders read)."""
        import launcher
        reads = []
        real = experimental.read_settings

        def read(user_dir):
            reads.append(user_dir)
            return real(user_dir)
        with mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "row"), mock.patch.object(launcher, "game_install_dir", return_value=None), \
                mock.patch.object(experimental, "read_settings", side_effect=read), \
                mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": server_env, "BNE_CLIFFS": "off"}, clear=False):
            launcher.start_server(a_dir, list(extra), os.path.join(a_dir, "logs", "server.log"))
        return popen.call_args.args[0], popen.call_args.kwargs["env"], reads

    def folders(self, root):
        a, b = os.path.join(root, "A"), os.path.join(root, "B")
        write_settings(a, self.A)
        write_settings(b, self.B)
        return a, b

    def assert_one_profile(self, cmd, env, reads, want):
        """earthd's own parser over the command (round 7 F5: the player's options kept as given) serves want, the
        folder of the start's one read and snapshot."""
        import cpupin
        import earthargs
        import launcher
        served = earthargs.build_parser(earthargs.LIGHT).parse_args(cmd[cmd.index("--server") + 1:]).user_dir
        self.assertEqual(os.path.join(launcher.ROOT, served), want)
        self.assertEqual(reads, [want], "the start's one read is of the folder the server serves")
        self.assertEqual(json.loads(env[cpupin.SNAPSHOT_ENV]).get("serverCores"), self.B["serverCores"])

    def test_profile_forms(self):
        """round 7 F5 (r259g): the forms earthd's argparse takes, the player's options never rewritten."""
        import launcher
        sp = launcher.server_profile
        a = os.path.join(os.getcwd(), "A")
        b = os.path.join(launcher.ROOT, "B")
        got = sp("A", ["--verbose"])
        self.assertEqual((got.user_dir, got.profile, got.refused), (a, a, None))
        for extra in (["--user-dir", "B"], ["--user-dir=B"], ["--user", "B"], ["--us=B"], ["--user-d", "B"],
                      ["--user-dir", "C", "--user-dir=B"]):
            with self.subTest(extra=extra):
                got = sp("A", ["--port", "1"] + extra + ["--verbose"])
                self.assertEqual((got.user_dir, got.profile, got.args.port, got.args.verbose), (a, b, 1, True))
        self.assertIsNotNone(sp("A", ["--u", "B"]).refused, "ambiguous (--update-check): earthd refuses it")
        self.assertEqual(sp("A", ["--update-check", "off"]).profile, a)
        self.assertEqual(sp("A", ["--", "--user-dir", "B"]).status, 2, "after --: earthd has no positionals")
        self.assertEqual(sp("A", ["--user-dir"]).status, 2, "no value: refused, as earthd does")

    def test_launcher_forwarded_profile(self):
        with tempfile.TemporaryDirectory() as root:
            a, b = self.folders(root)
            for extra in (["--user-dir=" + b], ["--user-dir", b], ["--user", b]):
                with self.subTest(extra=extra):
                    self.assert_one_profile(*self.spawn(a, extra), b)

    def test_launcher_restart_keeps_the_forwarded_profile(self):
        import launcher
        with tempfile.TemporaryDirectory() as root:
            a, b = self.folders(root)
            with mock.patch.object(launcher, "cache_dir_arg", return_value=None):
                extra = launcher.restart_extra(["--user-dir", b], ["--user-dir", b])
            self.assert_one_profile(*self.spawn(a, extra), b)

    def test_relative_profile_is_the_childs_root(self):
        """round 7 F5: a relative forwarded folder is left as given and is the child's (it runs in ROOT)."""
        import cpupin
        import launcher
        with tempfile.TemporaryDirectory() as root:
            a, b = self.folders(root)
            with mock.patch.object(launcher, "ROOT", root):
                cmd, env, reads = self.spawn(a, ["--user-dir", "B"])
            self.assertEqual(cmd[-2:], ["--user-dir", "B"], "the player's option kept")
            self.assertEqual(reads, [b])
            self.assertEqual(json.loads(env[cpupin.SNAPSHOT_ENV]).get("serverCores"), "4")

    def test_overlay_cannot_replace_launcher_variables(self):
        import cpupin
        with tempfile.TemporaryDirectory() as root:
            a, b = self.folders(root)
            cmd, env, reads = self.spawn(b, [], server_env=f"BNGEARTH_PARENT= {cpupin.SNAPSHOT_ENV}={{}} OTHER=1")
        self.assertEqual(env["BNGEARTH_PARENT"], str(os.getpid()))
        self.assertEqual(json.loads(env[cpupin.SNAPSHOT_ENV]).get("serverCores"), "4")
        self.assertEqual(env["OTHER"], "1", "the overlay still applies to anything else")

    def test_start_py_forwarded_profile(self):
        import start
        with tempfile.TemporaryDirectory() as root:
            a, b = self.folders(root)
            for args_extra in (["--", "--user-dir=" + b], ["--user", b], [f"--user-dir={b}", "--verbose"]):
                with self.subTest(extra=args_extra):
                    cmd, profile, extra, _skipped, refused = start.server_command("py", a, args_extra, "")
                    self.assertEqual((profile, refused), (b, None))
                    self.assertEqual(cmd[:4], ["py", start.EARTHD, "--user-dir", a])
                    self.assertEqual(cmd[4:], extra, "the player's options as given (round 7 F5)")
                    reads = []
                    with mock.patch.object(start.install, "say"), \
                            mock.patch.object(start, "server_log_path", return_value=None), \
                            mock.patch.object(experimental, "read_settings",
                                              side_effect=lambda u: reads.append(u) or dict(self.B)):
                        envs = []
                        start.run_restarting(cmd, profile, {"PATH": "x"}, run=lambda c, p, e: envs.append(e) or 0)
                    self.assertEqual(set(reads), {b})
        import inspect
        src = inspect.getsource(start.main)
        self.assertIn("cmd, user_dir, extra, skipped, refused = server_command(", src, "main serves and reads the one profile")
        self.assertIn("mod_dir=mod_dir", src, "main prepares the cliffs in the game's folder")

    def test_cliff_preparation_stays_in_the_launchers_folder(self):
        """own pass: the server serves the forwarded folder, but the cliff preparation writes the game's files (the
        mod install_mod put in the launcher's folder, the game's temp folder): it stays in the launcher's folder, with
        the choice of the served folder's one read."""
        import start
        with tempfile.TemporaryDirectory() as root:
            a, b = self.folders(root)
            with mock.patch("cliffstock.prepare_enabled") as prep:
                cmd, env, reads = self.spawn(a, ["--user-dir", b])
            self.assertEqual(reads, [b])
            self.assertEqual(prep.call_args.args[1], a)
            with mock.patch("cliffstock.prepare_enabled") as prep, mock.patch.object(start.install, "say"), \
                    mock.patch.object(start, "server_log_path", return_value=None), \
                    mock.patch.object(experimental, "read_settings", side_effect=lambda u: dict(self.B)):
                start.run_restarting(cmd, b, {"PATH": "x"}, run=lambda c, p, e: 0, mod_dir=a)
            self.assertEqual(prep.call_args.args[1], a)


class RestartExtraTest(unittest.TestCase):
    def test_cache_folder_read_again(self):
        import launcher
        first = ["--cache-dir", "/old", "--verbose"]
        with mock.patch.object(launcher, "cache_dir_arg", return_value="/new") as arg:
            self.assertEqual(launcher.restart_extra(["--verbose"], first), ["--cache-dir", "/new", "--verbose"],
                             "the folder picked on the settings page meanwhile")
            arg.assert_called_once_with(None)
            self.assertEqual(launcher.restart_extra(["--cache-dir", "/mine"], ["--cache-dir", "/mine"]),
                             ["--cache-dir", "/mine"], "the player's own --cache-dir stays")
            for own in (["--cache-d", "/mine"], ["--cache=/mine"], ["--verbose", "--cache-dir=~/c"]):
                self.assertEqual(launcher.restart_extra(own, own), own,
                                 f"{own}: earthd's parse sees the player's own folder (tq259 r8 own pass)")
            refused = ["--port", "bad"]
            self.assertEqual(launcher.restart_extra(refused, ["first"]), ["first"], "refused: as the first start")
        with mock.patch.object(launcher, "cache_dir_arg", return_value=None):
            self.assertEqual(launcher.restart_extra([], first), [], "back to the default folder")
        with mock.patch.object(launcher, "cache_dir_arg", side_effect=OSError("x")):
            self.assertEqual(launcher.restart_extra([], first), first, "unreadable: as the first start")


class StartPyTest(unittest.TestCase):
    def test_loop(self):
        import start
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(start.install, "say"), \
                mock.patch.object(start, "server_log_path", return_value=None):
            write_settings(folder, {"version": 3})
            base = {"PATH": "x"}
            runs = []

            def run(cmd, path, e):
                runs.append(dict(e))
                if len(runs) == 1:
                    write_settings(folder, {"version": 3, "expCatenary": True, "groundGrid": "2"})
                    return srvrestart.EXIT_CODE
                return 0
            self.assertEqual(start.run_restarting(["server"], folder, base, run=run), 0)
        self.assertEqual(len(runs), 2)
        self.assertNotIn("BNE_CATENARY", runs[0])
        self.assertEqual(runs[1].get("BNE_CATENARY"), "1", "the restarted server's environment made anew")
        self.assertEqual(runs[1]["PATH"], "x")
        self.assertTrue(all(r[srvrestart.ENV] == "1" for r in runs))
        self.assertEqual(base, {"PATH": "x"}, "the base environment untouched")
        # (Codex 2026-11-15: start.py never applied Ground grid) the restarted source server gets the 2 m ground
        self.assertNotIn(srvrestart.GROUND_ENV, runs[0])
        self.assertEqual(runs[1].get(srvrestart.GROUND_ENV), "2")
        self.assertEqual(len(runs[1][srvrestart.TIMES_ENV].split(",")), 1)

    def test_ground_grid_by_hand_wins_and_is_fixed(self):
        import start
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, {"version": 3, "groundGrid": "2"})
            env, _ids = start.server_env(folder, {srvrestart.GROUND_ENV: "1"})
            self.assertEqual(env[srvrestart.GROUND_ENV], "1")
            self.assertIn("groundGrid", json.loads(env[srvrestart.START_ENV])["fixed"])
            env, _ids = start.server_env(folder, {})
            self.assertEqual(env[srvrestart.GROUND_ENV], "2")
            self.assertEqual(json.loads(env[srvrestart.START_ENV])["fixed"], [])

    def test_limit_and_crash(self):
        import start
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(start.install, "say"), \
                mock.patch.object(start, "server_log_path", return_value=None):
            calls = []
            code = start.run_restarting(["server"], folder, {},
                                        run=lambda c, p, e: calls.append(1) or srvrestart.EXIT_CODE,
                                        limiter=srvrestart.Limiter(most=2))
            self.assertEqual((code, len(calls)), (srvrestart.EXIT_CODE, 3), "two restarts, then it stays stopped")
            calls.clear()
            self.assertEqual(start.run_restarting(["server"], folder, {}, run=lambda c, p, e: calls.append(1) or 1), 1)
            self.assertEqual(len(calls), 1, "a crash is not restarted")

def case_variants(name, n, seed):
    """lower, upper, title and n seeded random case variants of name (the exact name included once)."""
    import random
    rnd = random.Random(seed)
    out = {name, name.lower(), name.upper(), name.title()}
    while len(out) < n + 4:
        out.add("".join(c.upper() if rnd.random() < 0.5 else c.lower() for c in name))
    return sorted(out)


def win_view(env):
    """What a Windows child sees of env: one entry per case-folded name, the last-inserted one winning (CPython's
    _winapi environment dedup)."""
    out = {}
    for k, v in env.items():
        out[k.upper()] = v
    return out


class Round7EnvTest(unittest.TestCase):
    """tq259 round 7 (Codex r259f-ecore #1): one child environment. On Windows a spawn env holds one key per
    case-folded name and every launcher-owned name the launcher's value, whatever case variants BNGE_SERVER_ENV, an
    add-on's extra variables or a start.py base env carry; every write goes through childenv.put."""

    def assertOneKeyPerName(self, env):
        ups = [k.upper() for k in env]
        dup = sorted({u for u in ups if ups.count(u) > 1})
        self.assertEqual(dup, [], "one key per case-folded name")

    def test_put_every_case_variant(self):
        import childenv
        name = "BNE_CLIFFS"
        import itertools
        letters = [i for i, c in enumerate(name) if c.isalpha()]
        variants = []
        for mask in itertools.product((0, 1), repeat=len(letters)):
            chars = list(name)
            for bit, i in zip(mask, letters):
                chars[i] = chars[i].lower() if bit else chars[i]
            variants.append("".join(chars))
        self.assertEqual(len(variants), 2 ** len(letters))
        for v in variants:
            # an alias inserted after the real name, then the launcher's write of the real name
            env = {"PATH": "p", name: "old", v: "alias", "Z": "z"}
            childenv.put(env, name, "on", win=True)
            self.assertOneKeyPerName(env)
            self.assertEqual(win_view(env)[name], "on", v)
            self.assertEqual(win_view(env)["PATH"], "p")
            # the variant written over the real name: the variant's value under the upper-case key
            env = {name: "old", "PATH": "p"}
            childenv.put(env, v, "x", win=True)
            self.assertEqual(env, {"PATH": "p", name: "x"}, v)
            # off Windows: a plain assignment, case-sensitive
            env = {name: "old"}
            childenv.put(env, v, "x", win=False)
            self.assertEqual(env[v], "x")
            if v != name:
                self.assertEqual(env[name], "old")
        env = {}
        childenv.overlay(env, "bne_cliffs=on  =x novalue LD_PRELOAD=/a=b Bne_Cliffs=1", win=True)
        self.assertEqual(env, {"LD_PRELOAD": "/a=b", "BNE_CLIFFS": "1"}, "items in order through put")

    def launch(self, server_env, extra_os=None, cliffs=False):
        """One launcher.start_server with BNGE_SERVER_ENV=server_env under childenv.WIN; (child env, the env the cliff
        preparation was handed or None)."""
        import childenv
        import cliffsettings
        import cliffstock
        import launcher
        seen = {}

        def prep(game_dir, user_dir, env=None, diagnostic=None):
            seen["env"] = dict(env)
        osenv = {"BNGE_SERVER_ENV": server_env}
        osenv.update(extra_os or {})
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "telemetry_on", return_value=False), \
                mock.patch.object(launcher, "pick_cache_dir", return_value="/cache"), \
                mock.patch.object(childenv, "WIN", True), \
                mock.patch.object(cliffstock, "prepare_enabled", side_effect=prep), \
                mock.patch.dict(os.environ, osenv, clear=False):
            # (Windows' os.environ holds one upper-case key per name: "bne_cliffs" set above is "BNE_CLIFFS" there,
            # so the names set here are compared folded, or the cleanup took them out again)
            held = {k.upper() for k in osenv} if os.name == "nt" else set(osenv)
            for k in [k for k in os.environ if k.upper().startswith(("BNE_", "BNGEARTH_"))
                      and (k.upper() if os.name == "nt" else k) not in held]:
                os.environ.pop(k, None)
            if cliffs:
                os.environ["BNE_CLIFFS"] = "on"
            write_settings(folder, {"version": 4})
            launcher.start_server(folder, [], os.path.join(folder, "server.log"))
        return popen.call_args.kwargs["env"], seen.get("env")

    OWNED = ("BNGEARTH_PARENT", "BNGEARTH_SETTINGS_SNAPSHOT", srvrestart.ENV, srvrestart.START_ENV,
             srvrestart.TIMES_ENV)

    def test_launcher_owned_names_win_over_overlay_aliases(self):
        base, _ = self.launch("")
        self.assertEqual(base["BNGEARTH_PARENT"], str(os.getpid()))
        for i, name in enumerate(self.OWNED):
            for v in case_variants(name, 12, i):
                env, _ = self.launch(f"{v}=bogus")
                self.assertOneKeyPerName(env)
                self.assertEqual(win_view(env)[name], base[name], v)

    def test_launcher_cliff_names(self):
        import cliffsettings
        base, prep = self.launch("", cliffs=True)
        self.assertIn(cliffsettings.CHOICES_ENV, base)
        for v in case_variants(cliffsettings.CHOICES_ENV, 12, 7):
            env, prep = self.launch(f"{v}=bogus", cliffs=True)
            self.assertOneKeyPerName(env)
            self.assertEqual(win_view(env)[cliffsettings.CHOICES_ENV], base[cliffsettings.CHOICES_ENV], v)
            self.assertEqual(win_view(prep)[cliffsettings.CHOICES_ENV], base[cliffsettings.CHOICES_ENV], v)
        for v in case_variants("BNE_CLIFFS", 12, 8):
            env, prep = self.launch(f"{v}=on")
            self.assertOneKeyPerName(env)
            self.assertEqual(win_view(env).get("BNE_CLIFFS"), "on", v)
            self.assertEqual(prep.get("BNE_CLIFFS"), "on", "the preparation reads what the child will: " + v)
            self.assertEqual(env.get("BNGE_CACHE_DIR"), "/cache", v)
            self.assertIn(cliffsettings.CHOICES_ENV, env, v)

    def test_supervisor_env_failure_publishes_no_marks(self):
        """design review r259g F1: the restart bundle is computed before any of it is published; a failure leaves no
        RESTARTABLE=1 and no inherited START_ENV/TIMES_ENV, in srvrestart and in both supervisors' handlers."""
        import launcher
        env = {srvrestart.ENV: "1", srvrestart.START_ENV: "inherited", srvrestart.TIMES_ENV: "1.0", "PATH": "x"}
        with mock.patch.object(srvrestart, "supervisor_part", side_effect=ValueError("bad")):
            with self.assertRaises(ValueError):
                srvrestart.supervisor_env(env, {})
        self.assertEqual(env, {"PATH": "x"})
        self.assertEqual(launcher.RESTART_MARKS, (srvrestart.ENV, srvrestart.START_ENV, srvrestart.TIMES_ENV))
        env = {srvrestart.ENV: "1", srvrestart.START_ENV: "inherited"}
        with mock.patch.object(launcher, "_srvrestart", side_effect=ImportError("x")), \
                mock.patch.object(launcher, "say"):
            launcher.restart_env("/u", env, (), {})
        self.assertEqual(env, {})
        import start
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(srvrestart, "supervisor_part", side_effect=ValueError("bad")), \
                mock.patch.object(start, "_srvrestart", return_value=srvrestart):
            env, _ = start.server_env(folder, {"PATH": "x", srvrestart.ENV: "1", srvrestart.TIMES_ENV: "9"})
        self.assertNotIn(srvrestart.ENV, env)
        self.assertNotIn(srvrestart.TIMES_ENV, env)

    def test_inherited_aliases_canonical_at_entry(self):
        """design review r259g F1: the spawn env is canonical from its first lookup: aliases already in the launcher's
        own environment (a hand-made one: Windows' os.environ never holds two) are one key, the last one."""
        env, prep = self.launch("", extra_os={"bne_cliffs": "on", "Bne_Cliffs": "1"})
        self.assertOneKeyPerName(env)
        self.assertEqual(win_view(env).get("BNE_CLIFFS"), "1")
        self.assertEqual(prep.get("BNE_CLIFFS"), "1", "the preparation saw the same value")

    def test_start_py_server_env(self):
        import childenv
        import start
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(childenv, "WIN", True):
            write_settings(folder, {"version": 4})
            base, _ = start.server_env(folder, {"PATH": "x"}, overture_release="r1")
            for i, name in enumerate(self.OWNED[1:] + ("BNGE_OVERTURE_RELEASE",)):
                for v in case_variants(name, 12, 20 + i):
                    # the real name earlier, an alias after it (a hand-made base env)
                    env, _ = start.server_env(folder, {"PATH": "x", name: "early", v: "bogus"}, overture_release="r1")
                    self.assertOneKeyPerName(env)
                    self.assertEqual(win_view(env)[name], base[name], v)


class Round7WorkerProfileTest(unittest.TestCase):
    """tq259 round 7 (Codex r259f-ecore #3): earthd's workers (aerialpacks.consent) read the folder earthd serves,
    never an inherited BNGE_USER_DIR of another profile; no folder: none inherited either."""

    def test_served_folder_replaces_inherited(self):
        import argparse
        import earthd
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            for given, want in ((b, os.path.abspath(b)), ("", None), (None, None)):
                args = argparse.Namespace(max_ram_gb=None, user_dir=given, nice=earthd.NICE, pin="off")
                with mock.patch.dict(os.environ, {"BNGE_USER_DIR": a}, clear=False):
                    earthd.start_cores(args)
                    self.assertEqual(os.environ.get("BNGE_USER_DIR"), want, repr(given))

    def test_served_folder_keeps_link_dotdot(self):
        """design review r259g F3: "link/.." is the folder the kernel opens (the link's parent's), not the lexical
        parent: the consent reader reads that folder's choice."""
        import argparse
        import aerialpacks
        import earthd
        import telemetry
        # (Windows resolves ".." lexically before the kernel sees the path: there "link/.." is t itself, so
        # earthd.served_dir is abspath on win32 and the served folder whose choice is read is t)
        win = sys.platform == "win32"
        with tempfile.TemporaryDirectory() as t:
            real = os.path.join(t, "real")
            os.makedirs(os.path.join(real, "sub"))
            try:
                os.symlink(os.path.join(real, "sub"), os.path.join(t, "link"))
            except OSError:
                if not win:     # (Windows: a link needs a privilege there and its "..", lexical, never follows it)
                    raise
            write_settings(real, {"telemetryChoice": telemetry.CONSENT_VERSION, "telemetry": not win})
            write_settings(t, {"telemetryChoice": telemetry.CONSENT_VERSION, "telemetry": win})
            given = os.path.join(t, "link", "..")
            args = argparse.Namespace(max_ram_gb=None, user_dir=given, nice=earthd.NICE, pin="off", telemetry="on",
                                      offline=False)
            with mock.patch.dict(os.environ, {"BNGE_USER_DIR": t}, clear=False), \
                    mock.patch.object(telemetry, "ON", True):
                os.environ.pop("CI", None)
                os.environ.pop("BNE_TELEMETRY", None)
                earthd.start_cores(args)
                self.assertEqual(os.environ["BNGE_USER_DIR"], t if win else given)
                self.assertTrue(aerialpacks.consent(), "the served folder's choice (POSIX: real, not the lexical "
                                                       "parent's; Windows: the lexical parent t)")
            cwd = os.getcwd()
            try:
                os.chdir(t)
                self.assertEqual(earthd.served_dir("link/.."), t if win else os.path.join(t, "link/.."))
            finally:
                os.chdir(cwd)



class Round7FirstReadTest(unittest.TestCase):
    """design review r259g F2: a supervisor's first start has one settings read, made before the mod's install, used
    by the texture plan (its frozen cliff choice), the banner and that start; restarts read anew."""

    def test_launcher_start_server_takes_the_first_read(self):
        import launcher
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "start_settings", side_effect=AssertionError("read again")):
            launcher.start_server(folder, [], os.path.join(folder, "server.log"),
                                  read=({"version": 4, "expAiTunnels": True}, True))
        env = popen.call_args.kwargs["env"]
        self.assertTrue(json.loads(env[srvrestart.START_ENV])["values"]["expAiTunnels"])
        # (on Windows "/b" is root-relative: the child's drive, its folder ROOT's; components kept as given)
        self.assertEqual(launcher.served_folder("/a", ["--user-dir", "/b"]),
                         os.path.splitdrive(launcher.ROOT)[0] + "/b")

    def test_start_py_first_env_used_once(self):
        import start
        reads = []
        with tempfile.TemporaryDirectory() as folder:
            first = start.server_env(folder, {"PATH": "x"}, ())
            pick = types.SimpleNamespace(release=lambda: "r9", cache_dir="/c", why="test")
            envs = []
            with mock.patch.object(start, "server_env", side_effect=lambda *a, **k: reads.append(1) or first):
                start.run_restarting(["x"], folder, {"PATH": "x"}, run=lambda c, p, e: envs.append(e) or 0,
                                     pick=pick, first_env=first)
        self.assertEqual(reads, [], "the first start is main's read")
        self.assertEqual(envs[0]["BNGE_OVERTURE_RELEASE"], "r9")
        self.assertNotIn("BNGE_OVERTURE_RELEASE", first[0], "main's env not changed")

    def test_install_env_carries_the_frozen_choice_only(self):
        import start
        env = start.install_env({"BNGEARTH_CLIFF_CHOICES": "{}", "BNE_AI_TUNNELS": "on"})
        self.assertEqual(env.get("BNGEARTH_CLIFF_CHOICES"), "{}")
        self.assertEqual(env.get("BNE_AI_TUNNELS"), os.environ.get("BNE_AI_TUNNELS"))


class Round7ArgvTest(unittest.TestCase):
    """tq259 round 7, design review r259g F5: the final argv parsed with earthd's own option table (earthargs), never
    the player's options rewritten; help and refused commands start nothing; no abspath/normpath of a folder."""

    def sp(self, extra, user_dir="A"):
        import launcher
        return launcher.server_profile(user_dir, extra)

    def test_option_after_user_dir_is_not_its_value(self):
        for extra in (["--user-dir", "--offline"], ["--user-dir", "-v"], ["--port", "bad", "--user-dir", "B"],
                      ["--user-dir", "B", "--port", "bad"], ["--imagery", "nope", "--user-dir", "B"], ["--bogus"]):
            with self.subTest(extra=extra):
                got = self.sp(extra)
                self.assertEqual((got.profile, got.args, got.status), (None, None, 2))
                self.assertIn("error", got.refused)

    def test_values_earthd_takes(self):
        import launcher
        root = launcher.ROOT
        self.assertEqual(self.sp(["--user-dir=-v"]).profile, os.path.join(root, "-v"))
        self.assertEqual(self.sp(["--user-dir", "-1"]).profile, os.path.join(root, "-1"))
        drive = os.path.splitdrive(root)[0]     # (Windows: "/x" is root-relative, on the child's drive (ROOT's))
        self.assertEqual(self.sp(["--user-dir", "/bin/.."]).profile, drive + "/bin/..", "no abspath: /bin/.. is /usr")
        self.assertEqual(self.sp(["--user-dir", "/a/./b//c/../d"]).profile, drive + "/a/./b//c/../d")
        got = self.sp(["--user-dir="])
        self.assertEqual((got.profile, got.refused), ("", None), "an explicit empty folder stays empty")
        self.assertEqual(self.sp([], user_dir="").profile, "")

    def test_help_starts_nothing(self):
        for extra in (["-h"], ["--help"], ["--he"], ["--port", "1", "-h"]):
            with self.subTest(extra=extra):
                got = self.sp(extra)
                self.assertEqual((got.profile, got.status), (None, 0))
                self.assertIn("--user-dir", got.refused)

    def test_parsed_port_cache_and_telemetry(self):
        import launcher
        self.assertEqual(self.sp(["--po", "5"]).args.port, 5)
        self.assertEqual(self.sp([]).args.port, launcher.SERVER_PORT)
        self.assertIsNone(self.sp([]).args.cache_dir)
        self.assertEqual(self.sp(["--cache-d", "/c"]).args.cache_dir, "/c")
        for extra, want in (([], True), (["--off"], False), (["--offline"], False), (["--telemetry", "off"], False),
                            (["--tele=on"], False)):
            with self.subTest(extra=extra):
                parsed, options = launcher.server_options("/A", extra, telemetry=True)
                self.assertEqual(options[-2:] == ["--telemetry", "on"] and options[-2:] != extra[-2:], want)
                self.assertEqual(options[:len(launcher.RECOMMENDED)], launcher.RECOMMENDED)
                self.assertIsNone(parsed.refused)
        self.assertEqual(launcher.server_options("/A", ["--x"], telemetry=True)[0].status, 2)

    def test_windows_drive_relative_folder_refused(self):
        import ntpath
        import launcher
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "ROOT", "C:\\root"), \
                mock.patch.object(launcher.os.path, "join", ntpath.join):
            self.assertEqual(self.sp(["--user-dir", "D:profile"], "C:\\a").status, 2)
            self.assertEqual(self.sp(["--user-dir", "\\\\?\\C:\\x\\..\\y"], "C:\\a").profile,
                             "\\\\?\\C:\\x\\..\\y", "kept verbatim")
            self.assertEqual(self.sp(["--user-dir", "rel"], "C:\\a").profile, "C:\\root\\rel")

    def test_supervisors_refuse_before_anything_starts(self):
        import inspect
        import launcher
        import start
        with self.assertRaises(RuntimeError):
            launcher.start_server("/A", ["--user-dir"], "/nonexistent/server.log")
        src = inspect.getsource(launcher.run)
        self.assertLess(src.index("served = server_options("), src.index("install.install_mod("))
        self.assertNotIn("port_parser", src, "the port is earthd's parse")
        cmd, profile, extra, skipped, refused = start.server_command("py", "/A", ["--user-dir"], "")
        self.assertEqual((profile, refused[1]), (None, 2))
        src = inspect.getsource(start.main)
        self.assertLess(src.index("if refused is not None"), src.index("install.install_mod("))
        cmd, profile, extra, skipped, refused = start.server_command("py", "/A", ["--off", "--user", "B"], "",
                                                                     telemetry=True)
        self.assertEqual(cmd[4:], ["--off", "--user", "B"], "the player's options as given, no telemetry offline")
        self.assertEqual(profile, os.path.join(start.ROOT, "B"))



class Round8RefusalTest(unittest.TestCase):
    """tq259 round 8, Codex r259j #3a/b and #5: a command earthd refuses at run time (a drive-relative --cache-dir, the
    mesh-layout options in terrain mode) is refused by the supervisors' parse with earthd's text, before any Overture
    Pick, cache clear or install; the Windows drive-relative --user-dir is judged on the raw token, on any drive."""

    def sp(self, extra, user_dir="A"):
        import launcher
        return launcher.server_profile(user_dir, extra)

    def test_layout_refused_with_earthds_text(self):
        cases = {("--near-visual", "terrain", "--cells", "64"): "--cells 64 needs --near-visual mesh",
                 ("--near-visual", "terrain", "--block", "1024"): "--block 1024 needs --near-visual mesh",
                 ("--near-visual", "terrain", "--horizon"): "--horizon needs --near-visual mesh"}
        for extra, text in cases.items():
            with self.subTest(extra=extra):
                got = self.sp(list(extra))
                self.assertEqual((got.status, got.args), (2, None))
                self.assertIn(f"earthd: error: {text}", got.refused)
        for extra in (["--near-visual", "terrain", "--cells", "32", "--block", "2048", "--no-horizon"],
                      ["--near-visual", "mesh", "--cells", "64", "--horizon"], ["--cells", "64"]):
            with self.subTest(extra=extra):
                self.assertIsNone(self.sp(extra).refused)

    def test_drive_relative_cache_dir_refused(self):
        got = self.sp(["--cache-dir", "D:games"])
        self.assertEqual(got.status, 2)
        self.assertIn("earthd: error: --cache-dir: D:games has no \\ or / after the drive letter", got.refused)
        self.assertIsNone(self.sp(["--cache-dir", "D:/games"]).refused)

    def test_windows_drive_relative_on_the_same_drive_refused(self):
        import ntpath
        import launcher
        with mock.patch.object(launcher, "IS_WIN", True), mock.patch.object(launcher, "ROOT", "C:\\root"), \
                mock.patch.object(launcher.os, "getcwd", lambda: "C:\\cwd"), \
                mock.patch.object(launcher.os.path, "join", ntpath.join):
            self.assertEqual(self.sp(["--user-dir", "C:profile"], "C:\\a").status, 2, "same drive as ROOT")
            self.assertEqual(self.sp([], "C:profile").status, 2, "the supervisor's own folder")
            self.assertIn("--user-dir C:profile", self.sp([], "C:profile").refused)
            self.assertEqual(self.sp(["--user-dir", "\\profile"], "C:\\a").profile, "C:\\profile",
                             "rooted, no drive: not refused, on the child's (ROOT's) drive")
            self.assertEqual(self.sp(["--user-dir", "\\\\srv\\share\\x"], "C:\\a").profile,
                             "\\\\srv\\share\\x", "UNC kept")
            self.assertIsNone(self.sp(["--user-dir", "C:profile", "--user-dir", "C:\\x"], "C:\\a").refused,
                              "only the folder earthd serves (the last) counts")

    def test_refused_command_starts_no_pick(self):
        import launcher
        import overturepick
        import start
        refused = (["--", "--help"], ["--port", "bad", "--offline"], ["--near-visual", "terrain", "--cells", "64"],
                   ["--cache-dir", "D:games"])
        with mock.patch.object(overturepick, "Pick", side_effect=AssertionError("Pick made")) as made:
            for extra in refused:
                with self.subTest(extra=extra):
                    self.assertIsNone(launcher.overture_pick(types.SimpleNamespace(extra=list(extra),
                                                                                    cache_dir=None)))
                    self.assertIsNone(start.overture_pick(extra[1:] if extra[0] == "--" else list(extra)))
        made.assert_not_called()

    def test_refused_options_cache_is_offline(self):
        import launcher
        self.assertEqual(launcher.options_cache(["--port", "bad"], "/d"), (os.path.abspath("/d"), True))
        self.assertFalse(launcher.options_cache(["--port", "1"], "/d")[1])

    def test_earthd_run_checks_layout_through_earthargs_first(self):
        import inspect
        argv, sys.argv = sys.argv, ["earthd"]
        try:
            import earthd
        finally:
            sys.argv = argv
        src = inspect.getsource(earthd.run)
        self.assertIn("earthargs.layout_problem(args", src)
        self.assertNotIn("needs --near-visual mesh", src, "one copy of the layout rule")
        self.assertLess(src.index("layout_problem"), src.index("cdnmod.chain"), "refused before any fetch")



class Round8EnvTest(unittest.TestCase):
    """tq259 round 8, Codex r259j #4b/c, #6, #7: one input per decision. The installer's cliff choice and the child's
    come from one base (launcher.server_base_env); a failed freeze keeps no inherited choice; childenv folds ASCII
    only; start.py's restart metadata sees a hand-set name as the child does; the cliff preparation takes each
    generation's cache folder and the server's --offline."""

    CHOICE = {"version": 4, "naturalCliffs": True, "cliffTextures": "4k"}

    def launch(self, extra=(), osenv=None, settings=None):
        """launcher.start_server under fakes; (child env, the cliff preparation's env or None, the folder)."""
        import cliffstock
        import launcher
        seen = {}

        def prep(game_dir, user_dir, env=None, diagnostic=None):
            seen["env"] = dict(env)
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        with mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "telemetry_on", return_value=False), \
                mock.patch.object(launcher, "app_settings", return_value={}), \
                mock.patch.object(cliffstock, "prepare_enabled", side_effect=prep), \
                mock.patch.dict(os.environ, osenv or {}, clear=False):
            write_settings(folder, settings or self.CHOICE)
            launcher.start_server(folder, list(extra), os.path.join(folder, "server.log"))
            installer = launcher.install_env(folder, settings or self.CHOICE, launcher.server_profile(folder,
                                                                                                      list(extra)))
        return popen.call_args.kwargs["env"], seen.get("env"), installer

    def clean_env(self):
        return {k: v for k, v in os.environ.items() if not k.upper().startswith(("BNE_", "BNGEARTH_", "BNGE_"))}

    def test_installer_and_child_freeze_the_same_choice(self):
        import cliffsettings
        for osenv in ({"BNE_CLIFFS": "on", "BNGE_SERVER_ENV": "BNE_CLIFFS=off"},
                      {"BNE_CLIFFS": "off", "BNGE_SERVER_ENV": "BNE_CLIFFS=on"}):
            with self.subTest(osenv=osenv), mock.patch.dict(os.environ, self.clean_env(), clear=True):
                child, _prep, installer = self.launch(osenv=osenv)
                self.assertEqual(cliffsettings.CliffSettings.from_env(installer),
                                 cliffsettings.CliffSettings.from_env(child))

    def test_failed_freeze_keeps_no_inherited_choice(self):
        import cliffsettings
        import install
        inherited = cliffsettings.CliffSettings(True, True, "normal", "4k").published()
        osenv = {"BNE_CLIFFS": "on", cliffsettings.CHOICES_ENV: inherited}
        with mock.patch.dict(os.environ, self.clean_env(), clear=True), \
                mock.patch.object(cliffsettings, "frozen_env", side_effect=RuntimeError("x")):
            child, prep, _ = self.launch(osenv=osenv)
            # (round 9, Codex r259n P3 #6: the defaults published, "{}", rather than the variable dropped)
            self.assertEqual(child.get(cliffsettings.CHOICES_ENV), "{}")
            self.assertEqual(prep.get(cliffsettings.CHOICES_ENV), "{}")
            with mock.patch.dict(os.environ, osenv):
                self.assertEqual(install.freeze_cliff_choice("/u", {}).get(cliffsettings.CHOICES_ENV), "{}")

    def test_offline_server_prep_fetches_nothing(self):
        import clifftextures
        with mock.patch.dict(os.environ, self.clean_env(), clear=True):
            child, prep, installer = self.launch(["--offline"], osenv={"BNE_CLIFFS": "on"})
            self.assertEqual(prep[clifftextures.OFFLINE_ENV], "1")
            self.assertEqual(installer[clifftextures.OFFLINE_ENV], "1")
            self.assertNotIn(clifftextures.OFFLINE_ENV, child, "the preparation's alone")
            child, prep, installer = self.launch([], osenv={"BNE_CLIFFS": "on"})
            self.assertNotIn(clifftextures.OFFLINE_ENV, prep)
            self.assertNotIn(clifftextures.OFFLINE_ENV, installer)

    def test_source_overrides_offline_fetcher(self):
        import cliffsettings
        import clifftextures
        import netfetch
        seen = []
        env = {"BNE_CLIFFS": "on", cliffsettings.CHOICES_ENV:
               cliffsettings.CliffSettings(True, False, "normal", "4k").published(),
               "BNGE_CACHE_DIR": tempfile.gettempdir(), clifftextures.OFFLINE_ENV: "1"}
        with mock.patch.object(netfetch, "default_fetcher", side_effect=AssertionError("online fetcher")), \
                mock.patch.object(clifftextures, "pack_url", side_effect=lambda e, c, f: seen.append(f)):
            clifftextures.source_overrides({"a/cliff/b.dds": {"source": "b"}}, env)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].offline_flag)

    def test_ascii_fold_only(self):
        import childenv
        env = {"BNE_CLIFFS": "on"}
        childenv.put(env, "BNE_CLI\ufb00S", "x", win=True)
        self.assertEqual(env, {"BNE_CLIFFS": "on", "BNE_CLI\ufb00S": "x"}, "the ligature is not FF")
        childenv.put(env, "bne_cliffs", "off", win=True)
        self.assertEqual(env["BNE_CLIFFS"], "off")
        self.assertEqual(len(env), 2)

    def test_source_restart_sees_lowercase_hand_override(self):
        import childenv
        import start
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(childenv, "WIN", True):
            write_settings(folder, {"version": 4, "groundSource": "photos"})   # (the page's value = the hand's)
            env, _ids = start.server_env(folder, {"PATH": "x", "bne_gen_ground": "off"}, ())
        self.assertIn("groundSource", json.loads(env[srvrestart.START_ENV])["fixed"], "set by hand: fixed")

    def test_source_generation_cache_and_offline(self):
        import cliffstock
        import launcher
        import start
        preps, runs = [], []
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(cliffstock, "prepare_enabled",
                                  side_effect=lambda g, u, env=None, diagnostic=None: preps.append(dict(env))), \
                mock.patch.object(launcher, "app_settings", return_value={"cacheDir": "/saved-now"}), \
                mock.patch.object(start.install, "say"):
            pick = types.SimpleNamespace(release=lambda: None, cache_dir="/session", why="t")
            base = {"PATH": "x", "BNE_CLIFFS": "on"}
            for opts in (["--cache-dir", "/given", "--offline"], []):
                cmd = ["py", "earthd", "--user-dir", folder] + opts
                first = start.server_env(folder, base, ())
                start.run_restarting(cmd, folder, base, run=lambda c, p, e: runs.append(dict(e)) or 0, pick=pick,
                                     first_env=first)
        self.assertEqual(preps[0]["BNGE_CACHE_DIR"], os.path.abspath("/given"))
        self.assertEqual(preps[0]["BNGEARTH_PREP_OFFLINE"], "1")
        self.assertEqual(preps[1]["BNGE_CACHE_DIR"], os.path.abspath("/saved-now"),
                         "the folder saved now, not the session's (absolute: Windows gives it the drive)")
        self.assertNotIn("BNGEARTH_PREP_OFFLINE", preps[1])
        self.assertNotIn("BNGEARTH_PREP_OFFLINE", runs[0], "the preparation's alone")

    def test_preparation_cache_is_earthds_for_every_value(self):
        # tq259 round 9 (Codex r259n P2 #1, the attached-value part): the folder launcher.start_server tells the cliff
        # preparation is the one earthd's parse of the same options takes, for every value it takes
        # ("--cache-dir=--maps" was rebuilt as two tokens, "--maps" refused, and the saved folder was looked in)
        import launcher
        values = ["--maps", "-", "-x", "~/c", "rel/dir", "/abs/d", "a=b", "--offline", "--cache-dir"]
        for v in values:
            with self.subTest(v=v):
                opts = [f"--cache-dir={v}"]
                parsed = launcher.server_profile("", opts)
                self.assertIsNone(parsed.refused, v)
                self.assertEqual(parsed.args.cache_dir, v, "earthd takes the attached value as written")
                with mock.patch.object(launcher, "app_settings", return_value={"cacheDir": "/saved-now"}):
                    _env, prep, _ = self.launch(opts, {"BNE_CLIFFS": "on", "BNGE_SERVER_ENV": ""})
                self.assertEqual(prep["BNGE_CACHE_DIR"],
                                 os.path.abspath(os.path.join(launcher.ROOT, os.path.expanduser(v))))
                self.assertNotIn("BNGEARTH_PREP_OFFLINE", prep, "no value read as --offline")



class Round9FailedFreezeTest(unittest.TestCase):
    """tq259 round 9 (Codex r259n P3 #6): a start whose cliff choice cannot be frozen publishes the defaults explicitly
    (CHOICES_ENV "{}") in every env it hands on (the child's, the packaged preparation's, both installers', start.py's
    child and installer), so no consumer falls through to an inherited choice (CHOICES_ENV or START_ENV's values);
    the failure path writes the canonical key (ASCII fold only: a non-ASCII name that str.upper() folds onto ours is
    another variable and stays)."""

    CHOICE, launch, clean_env = Round8EnvTest.CHOICE, Round8EnvTest.launch, Round8EnvTest.clean_env

    def inherited(self):
        import cliffsettings
        four_k = cliffsettings.CliffSettings(True, True, "normal", "4k").published()
        return {"BNE_CLIFFS": "on", cliffsettings.CHOICES_ENV: four_k,
                cliffsettings.START_ENV: json.dumps({"values": json.loads(four_k)})}

    def assert_defaults(self, env, what):
        import cliffsettings
        self.assertEqual(env.get(cliffsettings.CHOICES_ENV), "{}", what)
        self.assertEqual(cliffsettings.CliffSettings.from_env(env).textures, "bundled", what)

    def test_packaged_start(self):
        import cliffsettings
        import install
        osenv = self.inherited()
        with mock.patch.dict(os.environ, self.clean_env(), clear=True), \
                mock.patch.object(cliffsettings, "frozen_env", side_effect=RuntimeError("x")):
            child, prep, installer = self.launch(osenv=osenv)
            self.assert_defaults(child, "child")
            self.assert_defaults(prep, "preparation")
            self.assert_defaults(installer, "launcher installer")
            with mock.patch.dict(os.environ, osenv):
                self.assert_defaults(install.freeze_cliff_choice("/u", {}), "standalone installer")
            start_only = {k: v for k, v in osenv.items() if k != cliffsettings.CHOICES_ENV}
            with mock.patch.dict(os.environ, start_only):
                self.assert_defaults(install.freeze_cliff_choice("/u", {}), "START_ENV only inherited")

    def test_source_start(self):
        import childenv
        import cliffsettings
        import start
        odd = "BNGEARTH_CLIFF_CHO\u0131CES"       # (dotless i: str.upper() makes it ours; ASCII folding does not)
        base = dict(self.inherited(), PATH="x", **{odd: "kept"})
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, self.clean_env(), clear=True), \
                mock.patch.object(cliffsettings, "frozen_env", side_effect=RuntimeError("x")):
            for win in (False, True):
                with self.subTest(win=win), mock.patch.object(childenv, "WIN", win):
                    env, _ids = start.server_env(folder, base, ())
                    self.assert_defaults(env, "source child")
                    self.assertEqual(env.get(odd), "kept", "another variable: not ours")
                    with mock.patch.dict(os.environ, self.inherited()):
                        self.assert_defaults(start.install_env(env), "source installer")
                        off = {k: v for k, v in env.items() if k != cliffsettings.CHOICES_ENV}
                        self.assert_defaults(start.install_env(off), "source installer, child without a choice")


class Round16CliffPublicationTest(unittest.TestCase):
    """tq259 round 16 (Codex r259t P3-3): a start's cliff choice is frozen once per server generation by its supervisor
    and every consumer takes that publication: the supervised child (earthd's capture_startup) honours CHOICES_ENV as
    published, "{}" (a failed freeze: the defaults) included, never its own settings read over it; the packaged
    launcher's first generation freezes once (first_start) for the mod's texture plan, the cliff preparation and the
    child. A direct earthd start (nothing published) still takes its own read."""

    CHOICE = {"version": 4, "naturalCliffs": True, "cliffTextures": "4k"}
    clean_env = Round8EnvTest.clean_env

    def capture(self, env, settings):
        import cliffsettings
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(cliffsettings, "SETTINGS", cliffsettings.SETTINGS):
            cliffsettings.capture_startup(settings=settings)
            return (cliffsettings.SETTINGS, cliffsettings.CliffSettings.from_env(dict(os.environ)),
                    json.loads(os.environ.get(cliffsettings.START_ENV, "{}")).get("values", {}))

    def test_child_honours_the_published_defaults(self):
        import cliffsettings
        four_k = json.loads(cliffsettings.CliffSettings(True, False, "normal", "4k").published())
        env = {"BNE_CLIFFS": "on", cliffsettings.CHOICES_ENV: "{}",
               cliffsettings.START_ENV: json.dumps({"values": four_k})}
        own, workers, page = self.capture(env, dict(self.CHOICE))
        self.assertEqual(own.textures, "bundled", "the server's own choice: the publication")
        self.assertEqual(workers.textures, "bundled", "republished to the workers")
        self.assertEqual(page.get("cliffTextures"), "bundled", "the restart page's value in force")
        self.assertEqual(own, cliffsettings.CliffSettings.from_env({"BNE_CLIFFS": "on"}, {}), "choices({})")

    def test_child_honours_a_published_choice(self):
        import cliffsettings
        published = cliffsettings.CliffSettings(True, False, "normal", "4k").published()
        own, workers, _ = self.capture({"BNE_CLIFFS": "on", cliffsettings.CHOICES_ENV: published}, {})
        self.assertEqual((own.textures, own.natural), ("4k", True))
        self.assertEqual(workers, own)
        own, _, _ = self.capture({"BNE_CLIFFS": "on", cliffsettings.CHOICES_ENV: "not json"}, dict(self.CHOICE))
        self.assertEqual(own.textures, "bundled", "a publication that does not parse: the defaults, not the read")

    def test_direct_start_takes_its_own_read(self):
        own, workers, page = self.capture({"BNE_CLIFFS": "on"}, dict(self.CHOICE))
        self.assertEqual((own.textures, own.natural), ("4k", True))
        self.assertEqual(workers, own)
        self.assertEqual(page.get("cliffTextures"), "4k")
        own, _, _ = self.capture({}, dict(self.CHOICE))
        self.assertEqual(own.textures, "bundled", "cliffs off: the defaults")

    def launch_first(self, freeze_fails):
        """launcher.first_start then the first start_server with its read; freeze_fails: the calls of
        cliffsettings.frozen_env (1-based) that raise. (child env, preparation env, installer env, freezes)"""
        import cliffsettings
        import cliffstock
        import launcher
        real = cliffsettings.frozen_env
        calls, seen = [], {}

        def freeze(*a, **k):
            calls.append(1)
            if len(calls) in freeze_fails:
                raise RuntimeError("freeze failed")
            return real(*a, **k)
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        write_settings(folder, self.CHOICE)
        with mock.patch.dict(os.environ, dict(self.clean_env(), BNE_CLIFFS="on"), clear=True), \
                mock.patch.object(cliffsettings, "frozen_env", side_effect=freeze), \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "telemetry_on", return_value=False), \
                mock.patch.object(launcher, "app_settings", return_value={}), \
                mock.patch.object(cliffstock, "prepare_enabled",
                                  side_effect=lambda g, u, env=None, diagnostic=None: seen.update(env=dict(env))):
            served = launcher.server_profile(folder, [])
            read, installer = launcher.first_start(folder, served)
            launcher.start_server(folder, [], os.path.join(folder, "server.log"), read=read)
        return popen.call_args.kwargs["env"], seen["env"], installer, len(calls)

    def test_packaged_first_generation_freezes_once(self):
        import cliffsettings
        name = cliffsettings.CHOICES_ENV
        for fails, want in (((), "4k"), ((1,), "bundled"), ((2,), "4k")):
            with self.subTest(fails=fails):
                child, prep, installer, freezes = self.launch_first(set(fails))
                self.assertEqual(freezes, 1, "one freeze for the first generation")
                self.assertEqual(child.get(name), installer.get(name))
                self.assertEqual(prep.get(name), installer.get(name))
                self.assertEqual(cliffsettings.CliffSettings.from_env(child).textures, want)


class Round16OwnPassTest(unittest.TestCase):
    """tq259 round 16 own pass: a restart generation (no first read) freezes anew from the file as saved then, and
    its child honours that generation's publication, not the first's; the launcher's own environment never holds a
    publication (it would make every later freeze and a direct earthd start from it take a stale choice)."""

    def test_restart_generation_freezes_anew(self):
        import cliffsettings
        import cliffstock
        import launcher
        name = cliffsettings.CHOICES_ENV
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        with mock.patch.dict(os.environ, dict(Round8EnvTest.clean_env(self), BNE_CLIFFS="on"), clear=True), \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "telemetry_on", return_value=False), \
                mock.patch.object(launcher, "app_settings", return_value={}), \
                mock.patch.object(cliffstock, "prepare_enabled"):
            write_settings(folder, {"version": 4, "cliffTextures": "4k"})
            read, _plan = launcher.first_start(folder, launcher.server_profile(folder, []))
            launcher.start_server(folder, [], os.path.join(folder, "server.log"), read=read)
            first = popen.call_args.kwargs["env"]
            write_settings(folder, {"version": 4, "cliffTextures": "bundled"})     # (changed on the page)
            launcher.start_server(folder, [], os.path.join(folder, "server.log"))  # (the restart: read anew)
            second = popen.call_args.kwargs["env"]
            self.assertNotIn(name, os.environ, "no publication in the launcher's own environment")
        self.assertEqual(cliffsettings.CliffSettings.from_env(first).textures, "4k")
        self.assertEqual(cliffsettings.CliffSettings.from_env(second).textures, "bundled")
        own = Round16CliffPublicationTest.capture(self, second, {"version": 4, "cliffTextures": "4k"})[0]
        self.assertEqual(own.textures, "bundled", "the restarted child: its generation's publication")


class Round8UploadsTest(unittest.TestCase):
    """tq259 round 8, Codex r259j #8: earthd's rule for sending anything (earthargs.reports_allowed: --telemetry on,
    not --offline, no CI, BNE_TELEMETRY not off) is published to its workers (UPLOADS_ENV, start_cores) and gates the
    aerial build requests; the supervisors' Telemetry line uses the same rule over the child's env."""

    def consent_after_start(self, telemetry, offline, env=()):
        import argparse
        import aerialpacks
        import earthd
        import telemetry as tel
        with tempfile.TemporaryDirectory() as t:
            write_settings(t, {"telemetryChoice": tel.CONSENT_VERSION, "telemetry": True})
            args = argparse.Namespace(max_ram_gb=None, user_dir=t, nice=earthd.NICE, pin="off", telemetry=telemetry,
                                      offline=offline)
            with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(tel, "ON", True):
                for k in ("CI", "BNE_TELEMETRY"):
                    os.environ.pop(k, None)
                os.environ.update(dict(env))
                earthd.start_cores(args)
                return aerialpacks.consent()

    def test_aerial_requests_follow_earthds_rule(self):
        self.assertTrue(self.consent_after_start("on", False))
        self.assertFalse(self.consent_after_start("on", True), "--offline")
        self.assertFalse(self.consent_after_start("off", False), "--telemetry off")
        self.assertFalse(self.consent_after_start(None, False), "no --telemetry on: a hand start")
        self.assertFalse(self.consent_after_start("on", False, {"CI": "1"}))
        self.assertFalse(self.consent_after_start("on", False, {"BNE_TELEMETRY": "off"}))

    def test_consent_without_earthd_is_no(self):
        import aerialpacks
        import telemetry as tel
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {"BNGE_USER_DIR": t}), \
                mock.patch.object(tel, "ON", True):
            write_settings(t, {"telemetryChoice": tel.CONSENT_VERSION, "telemetry": True})
            os.environ.pop("BNGEARTH_UPLOADS", None)
            self.assertFalse(aerialpacks.consent(), "not published: fail closed")

    def test_banner_rule_includes_ci_and_bne_telemetry(self):
        import launcher
        parsed = launcher.server_profile("A", ["--telemetry", "on"]).args
        self.assertTrue(launcher.reports_on(parsed, env={}))
        self.assertFalse(launcher.reports_on(parsed, env={"CI": "true"}))
        self.assertFalse(launcher.reports_on(parsed, env={"BNE_TELEMETRY": "Off"}))
        with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "BNE_TELEMETRY=off"}):
            os.environ.pop("CI", None)
            os.environ.pop("BNE_TELEMETRY", None)
            self.assertFalse(launcher.reports_on(parsed), "the child's base: BNGE_SERVER_ENV too")

    def test_earthd_uses_the_one_rule(self):
        import inspect
        import earthd
        self.assertIn("earthargs.reports_allowed(", inspect.getsource(earthd.start_cores))
        src = inspect.getsource(earthd)
        self.assertNotIn('os.environ.get("BNE_TELEMETRY", "on").lower()', src, "one copy: earthargs")



class Round17OneSerializationTest(unittest.TestCase):
    """tq259 round 17 (Codex r259w P3-4). Invariant: one server start publishes (cpupin.SNAPSHOT_ENV) the very text its
    applied settings dict was checked with; nothing serializes the dict a second time, so a failure after the first
    cannot hand the child another view (Codex: the 2 m grid applied, then "{}" published: Performance became Auto).
    Both launcher paths: the first generation (first_start's read) and a restart's own read."""

    SETTINGS = {"version": 4, "groundGrid": "2", "serverCoreClass": "performance"}

    def start(self, first, fails_from):
        """The child's env and how many serializations ran; fails_from: the 1-based call of cpupin.snapshot_text
        from which it raises MemoryError (None: never)."""
        import cliffstock
        import cpupin
        import launcher
        real, calls = cpupin.snapshot_text, []

        def text(d):
            calls.append(1)
            if fails_from is not None and len(calls) >= fails_from:
                raise MemoryError("injected")
            return real(d)
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        write_settings(folder, self.SETTINGS)
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BNE_", "BNGEARTH_", "BNGE_"))}
        with mock.patch.dict(os.environ, clean, clear=True), \
                mock.patch.object(cpupin, "snapshot_text", side_effect=text), \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"), \
                mock.patch.object(launcher, "telemetry_on", return_value=False), \
                mock.patch.object(launcher, "app_settings", return_value={}), \
                mock.patch.object(cliffstock, "prepare_enabled", return_value=None):
            read = launcher.first_start(folder, launcher.server_profile(folder, []))[0] if first else None
            launcher.start_server(folder, [], os.path.join(folder, "server.log"), read=read)
        return popen.call_args.kwargs["env"], len(calls)

    def test_one_view_whichever_serialization_fails(self):
        import cpupin
        for first in (True, False):
            for fails_from in (None, 2):            # (the second call, had there been one: Codex's MemoryError)
                with self.subTest(first=first, fails_from=fails_from):
                    env, calls = self.start(first, fails_from)
                    self.assertEqual(calls, 1, "one serialization per start")
                    self.assertEqual(json.loads(env[cpupin.SNAPSHOT_ENV]), self.SETTINGS)
                    self.assertEqual(env.get("BNGE_GROUND_SQUARE"), "2")

    def test_first_serialization_fails_one_view_of_defaults(self):
        import cpupin
        for first in (True, False):
            with self.subTest(first=first):
                env, calls = self.start(first, 1)
                self.assertEqual(calls, 1)
                self.assertEqual(env[cpupin.SNAPSHOT_ENV], "{}")
                self.assertNotIn("BNGE_GROUND_SQUARE", env, "the {} applied, as published")



class Round17SpawnOwnedTest(unittest.TestCase):
    """tq259 round 17 (Codex r259w P3-2). Invariant: once the server's Popen returns, start_server returns its handle
    (ServerProc): nothing after the spawn raises out of it, so the first launch's cleanup and a restart's publication
    always own the child (Codex: a log follower's Thread.start failing after Popen left the new server unowned, the
    restart still pointing at the old one). The console echo is best-effort."""

    def start(self, thread=None, opener=None):
        import launcher
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        child = FakeProc(None)
        patches = [mock.patch.object(launcher.subprocess, "Popen", return_value=child),
                   mock.patch.object(launcher.threading, "Thread", **(thread or {})),
                   mock.patch.object(launcher, "say"), mock.patch.object(launcher, "row")]
        if opener:
            patches.append(mock.patch.object(launcher, "open", opener, create=True))
        with contextlib.ExitStack() as st:
            for p in patches:
                st.enter_context(p)
            proc = launcher.start_server(folder, [], os.path.join(folder, "server.log"),
                                         read=({}, True, "{}", None))
        self.assertIsInstance(proc, launcher.ServerProc)
        self.assertIs(proc._p, child, "the handle of the child just started")

    def test_follower_start_fails(self):
        for exc in (RuntimeError("can't start new thread"), MemoryError()):
            with self.subTest(exc=type(exc).__name__):
                t = mock.MagicMock()
                t.return_value.start.side_effect = exc
                self.start(thread={"new": t})

    def test_follower_construction_fails(self):
        self.start(thread={"side_effect": MemoryError()})

    def test_log_close_fails_after_spawn(self):
        import io
        real = open

        def opener(path, mode="r", *a, **k):
            if str(path).endswith("server.log") and "w" in mode:
                f = io.StringIO()
                f.close = mock.Mock(side_effect=OSError("disk gone"))
                return f
            return real(path, mode, *a, **k)
        self.start(opener=opener)



class Round17OwnPassTest(unittest.TestCase):
    """tq259 round 17 own pass. (a) A read handed to start_server without its text (a 2-tuple) is serialized there,
    once, before anything is applied: a failure or a dict too large is the {} applied AND published. (b) A restart
    whose new child's log echo cannot start still publishes that child (the restart no longer points at the old pid)."""

    SETTINGS = Round17OneSerializationTest.SETTINGS

    def child_env(self, text=None, settings=None):
        import cpupin
        import launcher
        real, calls = cpupin.snapshot_text, []

        def wrapped(d):
            calls.append(1)
            return text(d) if text else real(d)
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BNE_", "BNGEARTH_", "BNGE_"))}
        with mock.patch.dict(os.environ, clean, clear=True), \
                mock.patch.object(cpupin, "snapshot_text", side_effect=wrapped), \
                mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc(None)) as popen, \
                mock.patch.object(launcher.threading, "Thread"), mock.patch.object(launcher, "say"):
            launcher.start_server(folder, [], os.path.join(folder, "server.log"),
                                  read=(dict(settings or self.SETTINGS), True))
        return popen.call_args.kwargs["env"], len(calls)

    def test_read_without_text(self):
        import cpupin
        env, calls = self.child_env()
        self.assertEqual((calls, json.loads(env[cpupin.SNAPSHOT_ENV]), env.get("BNGE_GROUND_SQUARE")),
                         (1, self.SETTINGS, "2"))
        for name, text in (("raises", mock.Mock(side_effect=MemoryError())),
                           ("too large", lambda d: ("{}", False))):
            with self.subTest(name):
                env, calls = self.child_env(text=text)
                self.assertEqual(calls, 1)
                self.assertEqual(env[cpupin.SNAPSHOT_ENV], "{}")
                self.assertNotIn("BNGE_GROUND_SQUARE", env, "the {} applied, as published")

    def test_restart_publishes_a_child_whose_echo_failed(self):
        import launcher
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        kids = [FakeProc(srvrestart.EXIT_CODE), FakeProc(None)]
        thread = mock.MagicMock()
        thread.return_value.start.side_effect = RuntimeError("can't start new thread")
        with mock.patch.object(launcher.subprocess, "Popen", side_effect=kids), \
                mock.patch.object(launcher.threading, "Thread", thread), \
                mock.patch.object(launcher, "say"), mock.patch.object(launcher, "row"), \
                mock.patch.object(launcher, "problem"), \
                mock.patch.object(launcher, "server_port_busy", return_value=False):
            def start():
                return launcher.start_server(folder, [], os.path.join(folder, "server.log"),
                                             read=({}, True, "{}", None))
            rs = launcher.RestartingServer(start, 47613, None)
            self.assertIs(rs.proc._p, kids[0])
            rs.poll()
            self.assertIsNone(rs.poll(), "restarted, the new child running")
            self.assertIs(rs.proc._p, kids[1], "the restart owns the new child")



class Round279Test(unittest.TestCase):
    """Codex r279-flip3: #2 the effective status by each feature's own reader; #3 the mod's restart-bound list."""

    def test_status_by_each_reader(self):
        # (BNE_ROADSIGNS=1 and BNE_CLIFF_WALLS=1 are off in roadsigns.ON / roads.CLIFF_WALLS_ON; BNE_DROP_RAILS=yes off in
        # droprails.enabled: the page must show them off, in a direct start and in a supervisor's fixed view)
        env = {"BNE_ROADSIGNS": "1", "BNE_CLIFF_WALLS": "1", "BNE_DROP_RAILS": "yes"}
        with tempfile.TemporaryDirectory() as folder:
            out, _fixed = srvrestart.start_view(folder, environ=dict(env), settings={})
            for sid in ("roadSigns", "expCliffWalls", "expDropRails"):
                self.assertIs(out[sid], False, "direct start: " + sid)
            part = srvrestart.supervisor_part({}, dict(env), dict(env))
            for sid in ("roadSigns", "expCliffWalls", "expDropRails"):
                self.assertIn(sid, part["fixed"])
                self.assertIs(part["values"][sid], False, "inherited override: " + sid)
        on = {"BNE_ROADSIGNS": "on", "BNE_CLIFF_WALLS": "on", "BNE_DROP_RAILS": "true"}
        out, _fixed = srvrestart.start_view(None, environ=on, settings={})
        self.assertTrue(out["roadSigns"] and out["expCliffWalls"] and out["expDropRails"])

    def test_mod_restart_keys_are_the_servers(self):
        import re
        import cliffsettings
        lua = (Path(__file__).resolve().parents[2] / "mod" / "beamng_earth" / "lua" / "ge" / "extensions" /
               "beamngEarth" / "settings.lua").read_text(encoding="utf-8")
        body = re.search(r"M\.RESTART_KEYS = \{(.*?)\}", lua, re.S).group(1)
        keys = set(re.findall(r"'([A-Za-z0-9]+)'", body))
        want = (set(srvrestart.SERVER_KEYS) | set(srvrestart.SUPERVISOR_KEYS) | set(cliffsettings.KEYS)
                | set(experimental.IDS) | {"maxRamGb"})
        self.assertEqual(keys, want)

    def test_mod_needs_are_the_servers(self):
        import re
        lua = (Path(__file__).resolve().parents[2] / "mod" / "beamng_earth" / "lua" / "ge" / "extensions" /
               "beamngEarth" / "settings.lua").read_text(encoding="utf-8")
        body = re.search(r"M\.NEEDS = \{(.*?)\}", lua, re.S).group(1)
        self.assertEqual(dict(re.findall(r"(\w+) = '(\w+)'", body)), experimental.NEEDS)
        self.assertEqual(set(experimental.NEEDS), {"expNlRoadSigns", "expLeafCycle", "expLocalSnow", "expLocalRoadState"})

    # Codex r279-weather P2: the dependent switches as in effect (Winter off: off), never a restart that cannot apply
    KIDS = ("expLeafCycle", "expLocalSnow", "expLocalRoadState")

    def test_view_winter_off_reports_children_off(self):
        d = {"version": 5, "expWinter": False}      # (the children's own choices: the default, on, kept in the file)
        v = srvrestart.view(d)
        self.assertFalse(v["expWinter"])
        for k in self.KIDS:
            self.assertFalse(v[k], k)
            self.assertTrue(experimental.value(d, k), k)    # (the saved choice itself kept)
        v = srvrestart.view({"version": 5})
        self.assertTrue(all(v[k] for k in self.KIDS + ("expWinter",)))
        v = srvrestart.view({"version": 5, "expLeafCycle": False})
        self.assertFalse(v["expLeafCycle"])
        self.assertTrue(v["expLocalSnow"] and v["expWinter"])

    def test_winter_off_by_hand_publishes_children_off_and_fixed(self):
        base = {"BNE_WINTER": "off"}
        env = dict(base)
        ids = experimental.apply(env, None, d={"version": 5})
        for k in ("BNE_LEAF_CYCLE", "BNE_LOCAL_WEATHER", "BNE_ROAD_STATE"):
            self.assertNotIn(k, env)                # (nothing of a child set while Winter is off by hand)
        self.assertFalse(set(self.KIDS) & set(ids))
        self.assertEqual(env["BNE_WINTER"], "off")
        part = srvrestart.supervisor_part({"version": 5}, env, base)
        for k in ("expWinter",) + self.KIDS:
            self.assertIn(k, part["fixed"], k)
            self.assertIs(part["values"][k], False, k)
        senv = {srvrestart.START_ENV: json.dumps(part)}
        senv.update(env)
        out, fixed = srvrestart.start_view(None, environ=senv, settings={"version": 5})
        for k in ("expWinter",) + self.KIDS:
            self.assertIs(out[k], False, k)
            self.assertIn(k, fixed, k)

    def test_child_by_hand_with_winter_off_is_not_in_effect(self):
        env = {"BNE_WINTER": "off", "BNE_LEAF_CYCLE": "on"}       # (no supervisor: earthd run by hand)
        out, _fixed = srvrestart.start_view(None, environ=env, settings={"version": 5})
        self.assertFalse(out["expLeafCycle"] or out["expWinter"])
        self.assertTrue(experimental.env_value(env, "expLeafCycle"))
        self.assertFalse(experimental.env_effective(env, "expLeafCycle"))

    def test_winter_on_by_hand_children_follow_the_page(self):
        base = {"BNE_WINTER": "on"}
        env = dict(base)
        experimental.apply(env, None, d={"version": 5, "expLeafCycle": False})
        self.assertNotIn("BNE_LEAF_CYCLE", env)
        self.assertEqual(env.get("BNE_ROAD_STATE"), "local")
        part = srvrestart.supervisor_part({"version": 5, "expLeafCycle": False}, env, base)
        self.assertEqual(part["fixed"], ["expWinter"])
        self.assertIs(part["values"]["expLeafCycle"], False)
        self.assertIs(part["values"]["expLocalRoadState"], True)

    # Codex r279-round2 P2: one dependency rule for apply, apply_defaults, the start view and the fixed parent
    def test_fixed_on_winter_keeps_children_under_saved_winter_off(self):
        base = {"BNE_WINTER": "on"}
        d = {"version": 5, "expWinter": False}          # (the page turned Winter off; Winter stays on by hand)
        env = dict(base)
        ids = experimental.apply(env, None, d=d)
        self.assertEqual(env.get("BNE_LEAF_CYCLE"), "on")
        self.assertEqual(env.get("BNE_ROAD_STATE"), "local")
        self.assertTrue(set(self.KIDS) <= set(ids))
        part = srvrestart.supervisor_part(d, env, base)
        self.assertEqual(part["fixed"], ["expWinter"])
        for k in ("expWinter",) + self.KIDS:
            self.assertIs(part["values"][k], True, k)   # (in effect: the client compares the page's choices to these)

    def test_fixed_on_road_signs_keeps_dutch_signs(self):
        base = {"BNE_ROADSIGNS": "on"}
        d = {"version": 5, "roadSigns": False, "expNlRoadSigns": True}
        env = dict(base)
        experimental.apply(env, None, d=d)
        self.assertEqual(env.get("BNE_NL_ROADSIGNS"), "on")
        part = srvrestart.supervisor_part(d, env, base)
        self.assertIn("roadSigns", part["fixed"])
        self.assertNotIn("expNlRoadSigns", part["fixed"])
        self.assertIs(part["values"]["expNlRoadSigns"], True)

    def test_apply_defaults_follows_the_dependency(self):
        env = {"BNE_WINTER": "off"}
        experimental.apply_defaults(env)
        for k in ("BNE_LEAF_CYCLE", "BNE_LOCAL_WEATHER", "BNE_ROAD_STATE"):
            self.assertNotIn(k, env)
        env = {}
        experimental.apply_defaults(env)
        self.assertEqual(env, experimental.default_env())   # (no hand-set parent: the same defaults as before)

    def test_apply_ids_leave_out_a_switch_set_off_by_hand(self):
        ids = experimental.apply({"BNE_WINTER": "off"}, None, d={"version": 5})
        self.assertNotIn("expWinter", ids)          # (the launcher's log never names Winter on when it is forced off)

    def test_road_state_gate_reported_off(self):
        for base in ({"BNE_WINTER": "heavy"}, {"BNE_WINTER_ROADS": "off"}):
            with self.subTest(base=base):
                env = dict(base)
                experimental.apply(env, None, d={"version": 5})
                self.assertEqual(env.get("BNE_ROAD_STATE"), "local")
                self.assertFalse(experimental.env_effective(env, "expLocalRoadState"))
                part = srvrestart.supervisor_part({"version": 5}, env, base)
                self.assertIs(part["values"]["expLocalRoadState"], False)
                self.assertIn("expLocalRoadState", part["fixed"])
                out, _f = srvrestart.start_view(None, environ=env, settings={"version": 5})
                self.assertFalse(out["expLocalRoadState"])     # (no supervisor: as the gate runs it)

    def test_leaf_calendar_publisher_needs_winter(self):
        import importlib
        import leafcycle
        try:
            for env, on in (({"BNE_WINTER": "off", "BNE_LEAF_CYCLE": "on"}, False),
                            ({"BNE_LEAF_CYCLE": "on"}, False),
                            ({"BNE_WINTER": "on", "BNE_LEAF_CYCLE": "on"}, True),
                            ({"BNE_WINTER": "heavy", "BNE_LEAF_CYCLE": "on"}, True)):
                with self.subTest(env=env), mock.patch.dict(os.environ, env, clear=True):
                    self.assertIs(importlib.reload(leafcycle).enabled(), on)
                    self.assertIs(experimental.env_effective(env, "expLeafCycle"), on)
        finally:
            importlib.reload(leafcycle)

if __name__ == "__main__":
    unittest.main()
