"""The server's RAM limit (the settings page's "Max RAM for BeamNG.Earth"): budget.py's limit and tiers by it, the
settings file read at start (cpupin.player_settings), the watchdog's requests to the workers (budget.shed_ask /
shed_asked) and its steps (memwatch._Watch: shed, then replace the pool holding the largest process)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import budget  # noqa: E402
import cpupin  # noqa: E402
import memwatch  # noqa: E402


class LimitTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_BUDGET": "", budget.SETTING_ENV: ""})
        p.start()
        self.addCleanup(p.stop)

    def test_auto_by_ram(self):
        self.assertAlmostEqual(budget.limit_mb(16.0), 0.33 * 16e9 / 2 ** 20, places=3)
        self.assertAlmostEqual(budget.limit_mb(32.0), 0.6 * 32e9 / 2 ** 20, places=3, msg="a big machine: 60 %")
        self.assertEqual(budget.limit_mb(64.0), 24576.0, "the cap: more RAM does not mean bigger caches")
        self.assertEqual(budget.limit_mb(128.0), 24576.0)
        self.assertEqual(budget.limit_mb(4.0), 1536.0, "the floor")
        with mock.patch.object(budget, "total_gb", return_value=None):
            self.assertEqual(budget.limit_mb(), 0.0, "unknown RAM, Auto: no limit")
            self.assertEqual(budget.tier(), "desktop")

    def test_setting_sets_limit_and_tier(self):
        with mock.patch.dict(os.environ, {budget.SETTING_ENV: "4"}):
            self.assertEqual(budget.setting_gb(), 4.0)
            self.assertEqual(budget.limit_mb(64.0), 4096.0)
            self.assertEqual(budget.tier(64.0), "small", "4 GB on a big PC: the small profile's caches")
            self.assertTrue(budget.small(64.0))
            self.assertFalse(budget.small_machine(64.0), "the CPU share stays the big PC's")
        with mock.patch.dict(os.environ, {budget.SETTING_ENV: "2"}):
            self.assertEqual(budget.tier(64.0), "lean")
        with mock.patch.dict(os.environ, {budget.SETTING_ENV: "32"}):
            self.assertEqual(budget.limit_mb(16.0), 0.9 * 16e9 / 2 ** 20, "never past 90 % of the RAM")
        for junk in ("auto", "", "-3", "x", "0"):
            with mock.patch.dict(os.environ, {budget.SETTING_ENV: junk}):
                self.assertEqual(budget.setting_gb(), 0.0, junk)

    def test_desktop_sizes(self):
        self.assertIsNone(budget.desktop_sizes(0))
        dem, md, shed, rot, road, far = budget.desktop_sizes(16384.0)
        self.assertEqual((dem, md, shed, rot), (512, 256, 3000, 4000))
        # the map data cache goes on growing with the limit past 16 GB (a 48 GB PC's Auto, 24 GB: a dense city's road
        # tiles decoded their cells' layers again and again in 256 MB)
        self.assertEqual(budget.desktop_sizes(24576.0)[1], 384)
        self.assertEqual(budget.desktop_sizes(20480.0)[1], 320)
        small = budget.desktop_sizes(budget.limit_mb(24.0))
        self.assertLess(small[0], 512)
        self.assertGreaterEqual(small[4], 3)


class HelpTest(unittest.TestCase):
    def test_server_help(self):
        """earthd's --help (argparse checks every help string: a bare '%' in --max-ram-gb's kept the server from
        starting at all on Python 3.14)."""
        import subprocess
        r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                         "earthd.py"), "--help"], capture_output=True, text=True,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("--max-ram-gb", r.stdout)


class SettingsFileTest(unittest.TestCase):
    def _settings(self, d):
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "settings"))
        with open(os.path.join(tmp, "settings", "beamngEarth.json"), "w") as f:
            json.dump(d, f)
        return tmp

    def test_read_and_applied(self):
        self.assertEqual(cpupin.player_settings(self._settings({"maxRamGb": "6"})).get("max_ram_gb"), 6.0)
        self.assertNotIn("max_ram_gb", cpupin.player_settings(self._settings({"maxRamGb": "auto"})))
        self.assertNotIn("max_ram_gb", cpupin.player_settings(self._settings({"maxRamGb": "nonsense"})))
        env = {}
        cpupin.apply_player_settings(self._settings({"maxRamGb": "6"}), 10, 10, environ=env)
        self.assertEqual(env.get(budget.SETTING_ENV), "6")
        env = {budget.SETTING_ENV: "3"}         # (--max-ram-gb, or the environment: wins)
        cpupin.apply_player_settings(self._settings({"maxRamGb": "6"}), 10, 10, environ=env)
        self.assertEqual(env[budget.SETTING_ENV], "3")


class AskTest(unittest.TestCase):
    """The watchdog's shed request through the shared block's header."""

    def setUp(self):
        self.saved = (budget._tree_shm, budget._tree_owner, budget._asked_seen, os.environ.get(budget.TREE_ENV))
        budget._tree_shm = None
        os.environ.pop(budget.TREE_ENV, None)
        self.assertTrue(budget.tree_init())

    def tearDown(self):
        budget.tree_close()
        budget._tree_shm, budget._tree_owner, budget._asked_seen, env = self.saved
        if env is None:
            os.environ.pop(budget.TREE_ENV, None)
        else:
            os.environ[budget.TREE_ENV] = env

    def test_asked_once_over_target(self):
        self.assertIsNone(budget.shed_asked(5000), "nothing asked yet")
        self.assertTrue(budget.shed_ask(1000))
        self.assertIsNotNone(budget.shed_asked(1500), "over the target: shed")
        self.assertIsNone(budget.shed_asked(1500), "the same request answered once")
        self.assertTrue(budget.shed_ask(2000))
        self.assertIsNone(budget.shed_asked(1500), "under the target: kept")
        self.assertTrue(budget.shed_ask(100))
        self.assertIsNone(budget.shed_asked(budget.SHED_FLOOR_MB - 1), "under the floor: kept")


class _Pool:
    def __init__(self, pids, inflight=0, workers=1):
        self._pool = mock.Mock(_processes={pid: None for pid in pids})
        self.inflight, self.workers = inflight, workers
        self.rotated = []

    def rotate(self, why, now=None):
        self.rotated.append(why)
        return True


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.saved = (dict(memwatch._state), budget.OVER, budget.LOW_FREE_GB, budget.LIMIT_MB,
                      getattr(budget, "OVER_LIMIT", False))
        memwatch._state.update(limit=4000.0, peak=0.0, sheds=0, rotations=0)
        budget.LOW_FREE_GB = 1.0
        self.t = [1000.0]
        self.w = memwatch._Watch(clock=lambda: self.t[0])
        self.asks = []
        p = mock.patch.object(budget, "shed_ask", side_effect=lambda mb: self.asks.append(mb) or True)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        memwatch._state.clear()
        memwatch._state.update(self.saved[0])
        budget.OVER, budget.LOW_FREE_GB, budget.LIMIT_MB, budget.OVER_LIMIT = self.saved[1:]
        budget.ROOM_MB, budget.POOL_MB = None, {}

    def test_a_burst_starts_only_where_it_fits(self):
        """Daytona session 2026-11-19: 7 far-tile burst processes (~0.7 GB each) started at 21-22 GB of a 24 GB limit
        took the server to 27.3 GB. The watchdog leaves the room and each pool's process size for the burst's check
        (pools.burst_fits), and the summary says where the memory is (by_pool)."""
        import pools
        far = _Pool([11, 12])
        far.name = "far tile"
        road = _Pool([13])
        road.name = "road tile"
        mbs = {1: 900, 11: 600, 12: 700, 13: 1000}
        memwatch._state["setting"] = 4.0            # (the player's own Max RAM: the room under it)
        self.assertEqual(self.w.step(mbs, 3200, 8000, [far, road]), "ok")
        self.assertEqual((budget.ROOM_MB, budget.POOL_MB), (800.0, {"far tile": 700, "road tile": 1000}))
        self.assertFalse(pools.burst_fits("far tile", 1), "one more at its working size (1400 MB): not in 800 MB")
        self.assertFalse(pools.burst_fits("bldfar", 7), "a pool not measured yet: at the working size (tq248)")
        line = memwatch.by_pool(mbs, [far, road])
        self.assertEqual(line, "far tile 2 x 700 max = 1300, road tile 1000, other 900")   # (pid 1: not this process)
        self.assertEqual(memwatch.by_pool({os.getpid(): 1500, 13: 1000}, [road]), "main 1500, road tile 1000")
        memwatch._state["setting"] = 0.0            # (Auto: what the system has free counts too, wg1126)
        self.w.step(mbs, 3200, 8000, [far, road])
        reserve = budget.LOW_FREE_GB * 1e9 / 2 ** 20
        self.assertAlmostEqual(budget.ROOM_MB, 8000 - reserve - 4096.0)
        self.assertTrue(pools.burst_fits("far tile", 2))
        self.assertFalse(pools.burst_fits("far tile", 3), "3 x 1400 MB: not in ~2950 MB (tq248)")
        self.w.step(mbs, 3200, 3000, [far, road])
        self.assertEqual(budget.ROOM_MB, 800.0, "the system short: the limit's room")
        memwatch._state["limit"] = 0.0
        self.w.step(mbs, 3200, 8000, [far, road])
        self.assertIsNone(budget.ROOM_MB)
        self.assertTrue(pools.burst_fits("far tile", 7), "no limit: no check")

    def test_under_soft_nothing(self):
        a, b = _Pool([11]), _Pool([12])
        self.assertEqual(self.w.step({1: 1000, 11: 1000, 12: 1000}, 3000, 8000, [a, b]), "ok")
        self.assertFalse(budget.OVER)
        self.assertEqual(self.asks, [])

    def test_shed_then_replace_the_largest(self):
        a, b, busy = _Pool([11]), _Pool([12, 13], workers=2), _Pool([14], inflight=5)
        mbs = {1: 1500, 11: 800, 12: 900, 13: 1200, 14: 2000}
        total = sum(mbs.values())
        memwatch._state["setting"] = 4.0            # (Auto would let a burst use the system's free memory)
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b, busy]), "shed")
        self.assertTrue(budget.OVER)
        self.assertAlmostEqual(self.asks[0], memwatch.SHED_SHARE * 4000 / 5)
        self.t[0] += 10
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b, busy]), "wait")
        self.t[0] += 15             # (over the limit 25 s, the shed 25 s ago)
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b, busy]), "rotate")
        self.assertEqual((len(a.rotated), len(b.rotated), len(busy.rotated)), (0, 1, 0),
                         "the largest process's pool without a backlog")
        self.assertEqual(memwatch._state["rotations"], 1)

    def test_burst_stopped_before_any_replacement(self):
        """tq248 (a player's 10 far-tile processes of 1.4 GB, 2026-12-02): over the limit for HARD_HOLD_S with a burst
        running, the burst stops ("burst"), in place of the replacement; the pools hand out one job at a time while
        over (budget.OVER_LIMIT)."""
        class Burst:
            def __init__(self):
                self.extra, self.stops = object(), []

            def stop_burst(self, why):
                self.stops.append(why)
                self.extra = None
                return True
        a, b = _Pool([11]), _Pool([12, 13], workers=2)
        burst = Burst()
        mbs = {1: 1500, 11: 800, 12: 900, 13: 1200}
        total = sum(mbs.values())                   # 4400 of 4000
        memwatch._state["setting"] = 4.0
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "shed")
        self.assertTrue(budget.OVER_LIMIT, "over: the pools one job at a time")
        self.t[0] += 10
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "wait")
        self.t[0] += memwatch.HARD_HOLD_S - 10
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "burst")
        self.assertEqual((len(burst.stops), a.rotated, b.rotated), (1, [], []), "the burst first, no replacement")
        self.t[0] += 15                             # (over 35 s, the shed 35 s ago: a replacement was due)
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "wait", "the extras' time to finish")
        self.t[0] += 60
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "rotate")
        self.assertEqual(len(burst.stops), 1)
        self.assertEqual(self.w.step({1: 1500, 11: 500}, 2000, 8000, [a, b], [burst]), "ok")
        self.assertFalse(budget.OVER_LIMIT, "under: as before")

    def test_short_system_lowers_the_limit(self):
        memwatch._state["limit"] = 8000.0
        mbs = {1: 2000, 11: 2000, 12: 2000}         # 6000 of 8000, but 200 MB available of a 954 MB reserve
        self.assertEqual(self.w.step(mbs, 6000, 200, [_Pool([11]), _Pool([12])]), "shed")
        self.assertLess(memwatch._state["eff"], 6000)

    def test_never_below_the_floor(self):
        """A low limit (an 8 GB PC's Auto ~2.5 GB, a 4 GB one's 1.5 GB) or one lowered while the computer is short of
        memory: held to FLOOR_MB, where the lean server's own process and a road process fit (1.10.0-beta: a 3 GB
        setting lowered to 1.2 GB, the server over it at every check)."""
        for limit, avail in ((1536.0, 8000), (2518.0, 8000), (3072.0, 0)):
            memwatch._state["limit"] = limit
            w = memwatch._Watch(clock=lambda: self.t[0])
            mbs = {1: 1700, 11: 700}                # (the lean layout: the server and its road process)
            self.assertEqual(w.step(mbs, 2400, avail, [_Pool([11])]), "ok", (limit, avail))
            self.assertEqual(memwatch._state["eff"], memwatch.FLOOR_MB)
            self.assertFalse(budget.OVER)
        self.assertEqual(memwatch.status()["limitMB"], round(memwatch.FLOOR_MB), "the settings page: what is held")
        memwatch._state["limit"] = 0.0
        self.assertEqual(memwatch.floored(0.0), 0.0, "no limit: none")

    def test_too_low_said_once_then_cleared(self):
        mbs = {1: 3000, 11: 2000}
        pools_ = [_Pool([11], inflight=5)]          # (a backlog: never replaced, the server stays over)
        with self.assertLogs("earthd.memwatch", "WARNING") as cm:
            for _ in range(40):
                self.w.step(mbs, 5000, 8000, pools_)
                self.t[0] += 5
        self.assertEqual(sum("too low" in r for r in cm.output), 1, cm.output)
        self.assertTrue(memwatch.status()["tooLow"])
        self.assertIn("Max RAM", memwatch.too_low())
        self.t[0] += 5
        self.w.step({1: 1500, 11: 500}, 2000, 8000, pools_)
        self.assertFalse(memwatch.status()["tooLow"])
        self.assertEqual(memwatch.too_low(), "")

    def test_too_low_names_the_pc_when_free_memory_held_it(self):
        # (a 32 GB setting held to a few GB because the PC itself was short of memory: the note must not say "raise
        # Max RAM", the user 2026-11-27)
        with memwatch._lock:
            saved = dict(memwatch._state)
            memwatch._state.update(limit=32768.0, setting=32.0, eff=4096.0, tooLow=True)
        try:
            msg = memwatch.too_low()
            self.assertIn("low on free memory", msg)
            self.assertIn("4.0 GB of its Max RAM (32 GB)", msg)
            self.assertNotIn("raise it", msg)
            with memwatch._lock:
                memwatch._state.update(eff=32768.0)
            self.assertIn("is too low for this place", memwatch.too_low())
        finally:
            with memwatch._lock:
                memwatch._state.clear()
                memwatch._state.update(saved)

    def test_status_and_live_setting(self):
        with mock.patch.dict(os.environ, {budget.SETTING_ENV: ""}), \
                mock.patch.object(budget, "total_gb", return_value=64.0), \
                mock.patch.object(memwatch, "start", return_value=True):
            mb = memwatch.set_setting(6)
            self.assertEqual(mb, 6144.0)
            s = memwatch.status()
            self.assertEqual((s["limitMB"], s["setting"], s["autoMB"]), (6144, 6.0, 24576))
            self.assertEqual(os.environ[budget.SETTING_ENV], "6.0")
            memwatch.set_setting("bad")
            self.assertEqual(memwatch.status()["limitMB"], 24576)


if __name__ == "__main__":
    unittest.main()


class OlderModuleTest(unittest.TestCase):
    """(Gemini on 01df0d0f) a module older than earthfast 637 loaded by a tool or test: the ceilings count swap whole,
    and an off watchdog asks nothing of the module."""

    def test_counted_whole_without_the_kernel(self):
        import fast
        with mock.patch.object(fast, "_ef", object()):
            self.assertEqual(budget.counted_mb(1000.0, 500.0), 1500.0)
            mb = budget.memory_mb()
            if sys.platform.startswith("linux"):
                self.assertGreater(mb, 1.0)

    def test_off_watchdog_never_requires_the_kernel(self):
        import fast
        with mock.patch.object(memwatch, "ON", False), \
                mock.patch.object(fast, "require", side_effect=AssertionError("required")):
            self.assertFalse(memwatch.start(4096.0))
            self.assertFalse(memwatch.start(0.0))
