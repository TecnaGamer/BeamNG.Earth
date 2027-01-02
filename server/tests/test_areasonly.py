"""The saved areas made without a game (areasonly.py, launcher.py --cache-areas): every area that is not done runs fast,
one after the other, with the settings of the road tiles' keys taken from the settings file; the launcher's window hears
of it and of its end. No network, no game: stub producers (test_areas)."""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import areas  # noqa: E402
import areasonly  # noqa: E402
from test_areas import BOX, StubServer, wait_for  # noqa: E402

BOX2 = (39.31, -76.62, 39.32, -76.61)
SAVED = {"townSigns": False, "germanJunctionSigns": True, "roadDetail": "basic"}


class Server(StubServer):
    def __init__(self):
        super().__init__()
        self.got, self.fast = {}, []

    def set_towns(self, v):
        self.got["towns"] = v

    def set_dej(self, v):
        self.got["dej"] = v

    def set_road_wear(self, v):
        self.got["wear"] = v

    def fast_precache(self, on):
        self.fast.append(on)


class OnlyTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.addCleanup(self.ended)     # (after the areas are closed, before the folder goes)
        self.dir, self.status = d.name, os.path.join(d.name, "status.json")
        import revisit
        import roadz
        self.addCleanup(setattr, roadz, "PROVIDER", roadz.PROVIDER)
        self.addCleanup(setattr, revisit, "CACHE_DIR", revisit.CACHE_DIR)
        for m, name, v in ((areas, "IDLE_WAIT_S", 0.02), (areas, "STATUS_S", 0.0), (areasonly, "START_S", 0.0),
                           (areasonly, "TICK_S", 0.02), (areasonly, "CALM_S", 0.3), (areasonly, "SAY_S", 0.0)):
            p = mock.patch.object(m, name, v)
            p.start()
            self.addCleanup(p.stop)
        self.saved = dict(SAVED)
        p = mock.patch("experimental.read_settings", side_effect=lambda user_dir: self.saved)
        p.start()
        self.addCleanup(p.stop)

    def saved_areas(self, *boxes, mode="data"):
        a = areas.Areas(self.dir, StubServer())
        for i, b in enumerate(boxes):
            ok, aid = a.add(*b, name=f"Area {i + 1}", mode=mode)
            self.assertTrue(ok, aid)

    def run_areas(self, s=None, start=True):
        s = s or Server()
        a = areas.Areas(self.dir, s)
        a.only = areasonly.Runner(a, "/user", self.status)
        self.addCleanup(a.close)
        if start:
            a.only.start()
            a.start()
        return a, s

    @staticmethod
    def ended():
        """The areas' threads are gone (Windows cannot remove a folder with an open file)."""
        for t in threading.enumerate():
            if t.name.startswith(("areas", "presave")) and t is not threading.current_thread():
                t.join(10)

    def watch(self, a):
        """The launcher's side beside it: (what it says, its answer once it has one)."""
        said, answer = [], []
        server = types.SimpleNamespace(poll=lambda: 0 if a.closed else None)
        real = time.sleep
        with mock.patch.object(areasonly.time, "sleep", side_effect=lambda t: real(min(t, 0.02))):
            answer.append(areasonly.watch(server, said.append, self.status))
        return said, answer[0]

    def test_every_area_fast_then_done(self):
        self.saved_areas(BOX, BOX2, mode="world")
        a, s = self.run_areas()
        said, answer = self.watch(a)
        self.assertTrue(answer)
        self.assertEqual([m["state"] for m in a.message()["areas"]], ["done", "done"])
        self.assertEqual(s.got, {"towns": False, "dej": True, "wear": "basic"})
        self.assertIn(True, s.fast)
        self.assertFalse(s.fast[-1])
        self.assertEqual(a.message()["fast"], "")

    def test_the_last_word_is_said_again_until_it_is_written(self):
        """Windows refuses to replace a file that the launcher reads at that moment: it waited for ever for "done"."""
        self.saved_areas(BOX)
        real, refused = os.replace, []

        def replace(src, dst):
            if dst == self.status and not refused:
                with open(src, encoding="utf-8") as f:
                    if json.load(f)["done"]:
                        refused.append(1)
                        raise PermissionError(13, "read by the launcher")
            return real(src, dst)
        with mock.patch.object(areasonly.os, "replace", side_effect=replace):
            a, s = self.run_areas()
            stop = threading.Timer(20.0, a.close)
            stop.start()
            self.addCleanup(stop.cancel)
            self.assertTrue(self.watch(a)[1])
        self.assertEqual(refused, [1])

    def test_what_is_done_or_paused_is_left(self):
        p = mock.patch.object(areas.Areas, "validity", lambda self, x: "v")
        p.start()
        self.addCleanup(p.stop)
        self.saved_areas(BOX, BOX2)
        a, s = self.run_areas(start=False)
        a.command("a1", "pause")
        a.only.start()
        a.start()
        self.assertTrue(self.watch(a)[1])
        self.assertEqual([m["state"] for m in a.message()["areas"]], ["paused", "done"])
        a.close()
        areasonly.forget(self.status)
        b, s2 = self.run_areas()
        self.assertTrue(self.watch(b)[1], "nothing to do: done")
        self.assertEqual((s2.mapdata.got, s2.dem.got), ([], []))

    def test_unreadable_settings_build_nothing(self):
        for bad in ({}, {"townSigns": "yes"}, {"roadDetail": "much"}, {"townSigns": 1}):
            with self.subTest(bad):
                self.saved = bad
                self.saved_areas(BOX)
                a, s = self.run_areas()
                said, answer = self.watch(a)
                self.assertFalse(answer)
                self.assertTrue(any("Nothing is built" in t for t in said), said)
                self.assertEqual(s.mapdata.got, [])
                a.close()
        self.assertIsNone(areasonly.take_settings(Server(), {"other": 1}), "never saved: the defaults")

    def test_a_game_that_connects_is_not_paused(self):
        self.saved_areas(BOX)
        a, s = self.run_areas(start=False)
        slow = s.mapdata.predownload
        s.mapdata.predownload = lambda *k: (time.sleep(0.02), slow(*k))[1]
        a.only.start()
        a.start()
        self.assertTrue(wait_for(lambda: a.message()["fast"] == "a1"))
        s.connections = [object()]
        self.assertTrue(wait_for(lambda: a.message()["fast"] == ""))
        self.assertTrue(wait_for(lambda: a.areas[0]["complete"], 30))
        time.sleep(0.5)
        self.assertFalse(a.only.done, "the server stays for the game")

    def test_fast_on_a_held_area_with_a_game(self):
        """A game is connected to a run without one: Fast ends the hold, so the area is made and the pause ends."""
        self.saved_areas(BOX)
        a, s = self.run_areas(start=False)
        s.connections = [object()]
        self.assertTrue(a.command("a1", "hold"))
        self.assertIsNone(a._next())
        self.assertTrue(a.command("a1", "fast"))
        self.assertEqual((a.message()["fast"], a.waits(a.areas[0])), ("a1", False))
        a.only.start()
        a.start()
        self.assertTrue(wait_for(lambda: a.areas[0]["complete"], 30))
        self.assertEqual(a.message()["fast"], "")
        s.connections = []
        a.areas[0].update(complete=False)
        a.command("a1", "hold")
        a.command("a1", "fast")
        self.assertTrue(a.areas[0]["held"], "without a game it stays held, for the next close")

    def test_the_log_names_no_area(self):
        """The server's log goes into the player's reports: an area's id, never its name."""
        areas.Areas(self.dir, StubServer()).add(*BOX, name="Grandma's house")
        s = Server()

        def refuse(key, layer):
            raise OSError("no such cell")
        s.mapdata.predownload = refuse
        with mock.patch.object(areas, "MAX_FAILED_PASSES", 1), self.assertLogs("earthd", "INFO") as logs:
            a, _ = self.run_areas(s)
            said, _ = self.watch(a)
        self.assertTrue(any("Grandma's house" in t and "unavailable" in t for t in said), said)
        text = "\n".join(logs.output)
        self.assertIn("areas: a1 ends with a note", text)
        self.assertNotIn("Grandma", text)
        self.assertNotIn("39.2", text)

    def test_running(self):
        self.assertFalse(areasonly.running(self.status))
        for doc, want in (({"done": False, "at": time.time()}, True), ({"done": True, "at": time.time()}, False),
                          ({"done": False, "at": time.time() - 3600}, False), ([], False)):
            with open(self.status, "w") as f:
                json.dump(doc, f)
            self.assertIs(areasonly.running(self.status), want, doc)

    def test_the_window(self):
        """One line for the area that runs, one for how many wait; nothing repeated while it stands."""
        self.saved_areas(BOX, BOX2, (39.35, -76.62, 39.36, -76.61))
        a, _ = self.run_areas(start=False)
        a.areas[0].update(state="running", done=30, total=120)
        self.assertEqual(a.only.look(), (["Area 1: downloading, 25 %", "2 more after that"], True))
        a.areas[0].update(_phase="trees", msg="a note")
        self.assertEqual(a.only.look()[0][0], "Area 1: adding trees, 25 % (a note)")
        a.areas[0].update(state="waiting", msg="offline: waiting")
        self.assertEqual(a.only.look()[0][0], "Area 1: offline: waiting")
        for x in a.areas:
            x.update(complete=True, state="done", msg="", _checked=True)
        self.assertEqual(a.only.look(), ([], False))

    def test_held_until_the_game_is_closed(self):
        s = Server()
        a = areas.Areas(self.dir, s)
        a.start()
        self.addCleanup(a.close)
        ok, held = a.add(*BOX, name="Held", hold=True, fast=True)
        ok, free = a.add(*BOX2, name="Free")
        self.assertTrue(wait_for(lambda: a.areas[1]["complete"]))
        m = a.message()["areas"]
        self.assertEqual((m[0]["state"], m[0]["held"], m[0]["done"], a.message()["fast"]), ("paused", True, 0, ""))
        self.assertNotIn("held", m[1])
        self.assertFalse(a.command(free, "hold"), "done: nothing to hold")
        import launcher
        self.assertEqual(launcher.held_areas(self.dir), ["Held"])
        a.close()
        b, _ = self.run_areas()         # (the run without the game)
        self.assertTrue(self.watch(b)[1])
        self.assertTrue(b.areas[0]["complete"] and b.areas[0]["held"])
        self.assertEqual(launcher.held_areas(self.dir), [])
        b.close()
        c = areas.Areas(self.dir, Server())     # (an update: what is missing waits for the next close)
        c.areas[0].update(complete=False, state="queued")
        self.assertIsNone(c._next())
        self.assertTrue(c.command(held, "resume"))
        self.assertEqual((c._next()["id"], "held" in c.message()["areas"][0]), (held, False))

    def test_held_areas_in_the_folder_the_server_uses(self):
        """--cache-dir as the server takes it: home expanded, relative to the app's folder, not to this process's."""
        import launcher
        areas.Areas(self.dir, StubServer()).add(*BOX, name="Held", hold=True)
        home, name = os.path.split(self.dir)
        with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
            self.assertEqual(launcher.held_areas(os.path.join("~", name)), ["Held"])
        with mock.patch.object(launcher, "ROOT", home):
            self.assertEqual(launcher.held_areas(name), ["Held"])
        with mock.patch.object(launcher.apppaths, "default_cache_dir", return_value=self.dir):
            self.assertEqual(launcher.held_areas(None), ["Held"])

    def test_hold_stops_what_runs(self):
        s = Server()
        real = s.mapdata.predownload
        s.mapdata.predownload = lambda *k: (time.sleep(0.02), real(*k))[1]
        a = areas.Areas(self.dir, s)
        a.start()
        self.addCleanup(a.close)
        ok, aid = a.add(*BOX, fast=True)
        self.assertTrue(wait_for(lambda: s.mapdata.got))
        self.assertTrue(a.command(aid, "hold"))
        self.assertEqual((a.message()["fast"], a.message()["areas"][0]["state"]), ("", "paused"))
        self.assertTrue(wait_for(lambda: a.current is None))
        n = len(s.mapdata.got)
        time.sleep(0.2)
        self.assertEqual(len(s.mapdata.got), n)
        self.assertTrue(a.command(aid, "fast"))
        self.assertTrue(wait_for(lambda: a.areas[0]["complete"], 30))

    def test_the_countdown(self):
        import launcher
        for keys, want in (([], "full"), (["\r"], "full"), ([None] * 5 + ["q"], "half"), (["x"], None), (["\x1b"], None)):
            n = iter([None] + keys)
            with mock.patch.object(launcher, "key_pressed", side_effect=lambda: next(n, None)), \
                    mock.patch.object(launcher, "held_in_the_way", return_value=None), \
                    mock.patch.object(launcher, "say") as say, mock.patch.object(launcher.time, "sleep"):
                self.assertEqual(launcher.offer_held(["Harbour"], 1, 3), want, keys)
                self.assertIn("Harbour", say.call_args_list[1][0][0])

    def test_the_app_or_the_game_opened_again(self):
        """No second server on the same port and download cache, during the countdown or right at its end."""
        import launcher
        for busy, alive, keys in (([True], [False], []), ([False], [True], []), ([True], [False], ["\r"]),
                                  ([False, True], [False, False], [])):
            n, b, g = iter([None] + keys), iter(busy), iter(alive)
            with mock.patch.object(launcher, "key_pressed", side_effect=lambda: next(n, None)), \
                    mock.patch.object(launcher, "server_port_busy", side_effect=lambda p: next(b, busy[-1])), \
                    mock.patch.object(launcher, "game_alive", side_effect=lambda: next(g, alive[-1])), \
                    mock.patch.object(launcher, "say") as say, mock.patch.object(launcher.time, "sleep"):
                self.assertIsNone(launcher.offer_held(["Harbour"], 47613, 6), (busy, alive))
                self.assertIn("again" if alive[-1] else "another", say.call_args[0][0])

    def test_the_held_servers_folder(self):
        """A download cache folder changed while the game ran: the held areas are there."""
        import launcher
        own = ["--weather", "off"]
        with mock.patch.object(launcher, "cache_dir_arg", return_value="/new"):
            self.assertEqual(launcher.held_server(own, ["--cache-dir", "/old"] + own, "/old"),
                             (["--cache-dir", "/new"] + own, "/new"))
            mine = ["--cache-dir", "/mine"]
            self.assertEqual(launcher.held_server(mine, mine, "/mine"), (mine, "/mine"))
        with mock.patch.object(launcher, "cache_dir_arg", return_value=None):
            self.assertEqual(launcher.held_server(own, ["--cache-dir", "/old"] + own, "/old"), (own, None))

    def test_a_game_that_connects_stops_held_areas(self):
        areas.Areas(self.dir, StubServer()).add(*BOX, name="Held", hold=True)
        s = Server()
        real = s.mapdata.predownload
        s.mapdata.predownload = lambda *k: (time.sleep(0.02), real(*k))[1]
        a, r = self.run_areas(s)
        self.assertTrue(wait_for(lambda: s.mapdata.got))
        s.connections = [object()]
        self.assertTrue(wait_for(lambda: a.current is None))
        n = len(s.mapdata.got)
        time.sleep(0.3)
        self.assertEqual((len(s.mapdata.got), a.areas[0]["complete"]), (n, False))
        s.connections = []
        a.wake.set()
        self.assertTrue(wait_for(lambda: a.areas[0]["complete"], 30))

    def dead(self):
        """A server whose downloads go through the real fetcher to a network without name lookup."""
        import socket
        import netfetch
        s = Server()
        s.built = set()
        s.net = f = netfetch.Fetcher()
        hosts = ("https://tiles.overturemaps.org/a/%d", "https://s3.amazonaws.com/elevation-tiles-prod/%d")
        n = iter(range(10 ** 6))

        def get(*k, **kw):
            i = next(n)
            f.get(hosts[i % 2] % i, kind="demand")
        s.mapdata.predownload = get
        s.dem.predownload = get
        s.prebuild_geo = lambda gx, gy: s.tried.append((gx, gy))       # (None: not complete)
        s.tried = []

        def lookup(host, *a, **k):
            raise socket.gaierror(11001, "getaddrinfo failed")
        p = mock.patch("socket.getaddrinfo", side_effect=lookup)
        p.start()
        self.addCleanup(p.stop)
        return s

    def test_no_internet_is_not_done(self):
        """The real fetcher's own errors (a host's first failures, then its circuit breaker), with and without the
        world: the area stays for the next run, nothing is built from nothing, and the run ends."""
        import launcher
        for mode, fast in (("data", True), ("world", True), ("world", False)):
            with self.subTest(mode=mode, fast=fast), tempfile.TemporaryDirectory() as d:
                areas.Areas(d, StubServer()).add(*BOX, name="Held", mode=mode, hold=True)
                s, a = self.dead(), None
                real = self.dir
                self.dir = d
                try:
                    with mock.patch.object(areasonly.Runner, "take", areasonly.Runner.take if fast else lambda r, a: None):
                        a, _ = self.run_areas(s)
                        said, ok = self.watch(a)
                finally:
                    self.dir = real
                a.close()
                self.ended()
                self.assertEqual((ok, a.areas[0]["complete"], s.tried), (False, False, []), said[-3:])
                self.assertEqual(launcher.held_areas(d), ["Held"], "asked again at the next close")

    def test_one_server_gone_for_good(self):
        """The others answer: after MAX_UNREACHED runs that reached nothing the area ends as ever ("unavailable"), its
        world built, and the next close of the game starts no run."""
        import launcher
        areas.Areas(self.dir, StubServer()).add(*BOX, name="Held", mode="world", hold=True)
        have, built, runs, data = set(), set(), 0, StubServer().mapdata
        with mock.patch.object(areas, "PASS_RETRY_MIN_S", 0.0):
            while launcher.held_areas(self.dir) and runs < 8:
                runs += 1
                areasonly.forget(self.status)   # (as the launcher does before each)
                s = self.dead()
                gone = s.mapdata.predownload
                s.mapdata = data                # (what came stays on disk)
                s.dem.have, s.dem.predownload, s.built = have, gone, built      # (the heights' server alone is gone)
                s.prebuild_geo = lambda gx, gy: (built.add((gx, gy)), f"k{gx}_{gy}")[1]
                a, _ = self.run_areas(s)
                self.watch(a)
                a.close()
                self.ended()
        self.assertTrue(a.areas[0]["complete"] and a.areas[0]["unavailable"] and built)
        self.assertEqual(runs, areas.MAX_UNREACHED + 1)
        self.assertNotIn("unreached", a.areas[0])

    def test_what_a_failed_download_says(self):
        import netfetch
        F = netfetch
        for e, want in ((F.HostUnavailable("x"), True), (F.Offline("x"), True), (F.FetchFailed("x"), True),
                        (F.FetchFailed("x", status=503), False), (F.BadResponse("x"), False), (F.NotFound("x"), False),
                        (F.Deferred("x"), False), (RuntimeError("geotile content not complete"), None)):
            self.assertIs(areas.no_answer(e), want, repr(e))
            outer = RuntimeError("the layer's own")
            outer.__cause__ = e
            self.assertIs(areas.no_answer(outer), want, repr(e))

    def test_nothing_made_for_long_ends(self):
        areas.Areas(self.dir, StubServer()).add(*BOX, name="Held", hold=True)
        with mock.patch.object(areasonly, "IDLE_S", 0.4), mock.patch.object(
                areas.Areas, "_pass", lambda a_, a: a_._wait(a, "offline: waiting", 600.0)):
            a, r = self.run_areas()
            said, ok = self.watch(a)
        self.assertEqual((ok, a.areas[0]["complete"]), (False, False))

    def test_the_server_ends_first(self):
        said = []
        self.assertFalse(areasonly.watch(types.SimpleNamespace(poll=lambda: 1), said.append, self.status))
        with open(self.status, "w") as f:           # (an earlier run's file, done: not this one's end)
            json.dump({"began": 1.0, "at": 1.0, "notes": [], "count": 0, "now": [], "done": True, "ok": True}, f)
        n = iter([None, None, 1])
        with mock.patch.object(areasonly.time, "sleep"):
            self.assertFalse(areasonly.watch(types.SimpleNamespace(poll=lambda: next(n)), said.append, self.status))

    def test_off(self):
        for v, want in ((None, None), ("", None), ("on", None), ("full", "full"), ("half", "half"),
                        ("held:half", "half"), ("held:", None)):
            env = {} if v is None else {areasonly.ENV: v}
            with mock.patch.dict(os.environ, env):
                if v is None:
                    os.environ.pop(areasonly.ENV, None)
                self.assertEqual(areasonly.mode(), want)
                self.assertEqual(areasonly.asked(), want is not None and not v.startswith("held:"))
        import revisit
        self.assertFalse(revisit.keyed_env(areasonly.ENV), "no part of any cache key")
        self.assertNotIn("areasonly.py", revisit.source_closure(os.path.dirname(os.path.abspath(areasonly.__file__))))
        self.assertIsNone(areas.Areas(self.dir, StubServer()).only)


if __name__ == "__main__":
    unittest.main()
