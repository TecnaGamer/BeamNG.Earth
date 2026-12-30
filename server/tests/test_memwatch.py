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

    def rotate(self, why, now=None, cell=None, no_backlog=False):
        self.rotated.append(why)
        return True


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.saved = (dict(memwatch._state), budget.OVER, budget.LOW_FREE_GB, budget.LIMIT_MB,
                      getattr(budget, "OVER_LIMIT", False), getattr(budget, "GATE_RELAXED", False))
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
        budget.OVER, budget.LOW_FREE_GB, budget.LIMIT_MB, budget.OVER_LIMIT, budget.GATE_RELAXED = self.saved[1:]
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

    def test_five_of_one_size(self):
        """All under the share: nobody is asked under the limit, and no gap starts; past it the largest is."""
        limit = memwatch._state["limit"]
        mbs = {1: 760, 11: 740, 12: 745, 13: 700, 14: 735}
        self.assertGreater(sum(mbs.values()), 0.9 * limit)
        self.assertEqual(self.w.step(mbs, sum(mbs.values()), 8000, []), "wait")
        self.assertEqual((self.asks, memwatch._state["sheds"]), ([], 0))
        self.t[0] += 10
        mbs = {1: 960, 11: 850, 12: 940, 13: 800, 14: 835}
        self.assertEqual(self.w.step(mbs, sum(mbs.values()), 8000, []), "shed")
        self.assertEqual([pid for pid in mbs if mbs[pid] >= self.asks[0]], [1, 12])
        self.t[0] += 10
        self.assertEqual(self.w.step(mbs, sum(mbs.values()), 8000, []), "wait", "one request a minute")
        small = {pid: 0.9 * budget.SHED_FLOOR_MB for pid in range(9)}      # (none would answer)
        self.t[0] += 60
        self.assertEqual(self.w.step(small, sum(small.values()), 8000, []), "wait")
        self.assertEqual(len(self.asks), 1)

    def test_nobody_asked_who_would_not_answer(self):
        """Eleven processes: an equal share's 1.25 times is under budget.SHED_FLOOR_MB, below which none drops, by its own
        count: that has the pages it shares with the others whole (Linux), the watch's only a part."""
        eff, floor = 5035.0, budget.SHED_FLOOR_MB
        mbs = {pid: floor - 20.0 for pid in range(11)}
        share = memwatch.SHED_SHARE * eff / len(mbs)
        self.assertLess(share, floor - 20.0)

        def ask(own):
            return memwatch.shed_from(mbs, sum(mbs.values()), eff, own)
        self.assertIsNone(ask(mbs.get))
        self.assertIsNone(ask(lambda pid: None), "gone meanwhile")
        self.assertEqual(ask(lambda pid: mbs[pid] + 26.0), share, "they would answer")
        self.assertIsNone(memwatch.shed_from({}, 0.0, eff, mbs.get))
        mbs[3] = floor                                  # (over it by the watch's count already)
        self.assertEqual(ask(mbs.get), share)

    def test_a_process_asked_answers(self):
        """This one's own count (budget.memory_mb), with the floor just under it and the watch's count of it."""
        mine, pid = budget.memory_mb(), os.getpid()
        if mine is None:
            self.skipTest("no count of this process")
        with mock.patch.object(budget, "SHED_FLOOR_MB", mine - 2.0):
            mbs = {pid: mine - 5.0, **{k: 1.0 for k in range(-20, 0)}}
            ask = memwatch.shed_from(mbs, 10.0, 100.0)
            self.assertIsNotNone(ask)
            self.assertGreaterEqual(mine, max(budget.SHED_FLOOR_MB, ask))

    def test_burst_stopped_before_any_replacement(self):
        """tq248: over the limit for HARD_HOLD_S with a burst running, the burst stops ("burst"), in place of the
        replacement; no pool's processes are replaced while the stopped burst's processes are alive (Codex r248a
        P1-2), up to pools.DRAIN_BLOCK_S (the fake burst here counts them however long); then the replacement."""
        class Burst:
            name = "far tile"

            def __init__(self):
                self.extra, self.stops, self.alive = object(), [], []

            def stop_burst(self, why, burst=None):
                if burst is not None and burst is not self.extra:
                    return False
                self.stops.append(why)
                self.extra, self.alive = None, [21, 22]
                return True

            def draining(self):
                return len(self.alive)

            def draining_pids(self):
                return list(self.alive)
        a, b = _Pool([11]), _Pool([12, 13], workers=2)
        burst = Burst()
        mbs = {1: 1500, 11: 800, 12: 900, 13: 1200}
        total = sum(mbs.values())                   # 4400 of 4000
        memwatch._state["setting"] = 4.0
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "shed")
        self.t[0] += 10
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "wait")
        self.assertTrue(budget.OVER_LIMIT, "over at two checks running: the background pools one job at a time")
        self.t[0] += memwatch.HARD_HOLD_S - 10
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "burst")
        self.assertEqual((len(burst.stops), a.rotated, b.rotated), (1, [], []), "the burst first, no replacement")
        mbs.update({21: 100, 22: 100})
        for _ in range(4):                          # (a replacement was due all along: 100 s of the burst's jobs)
            self.t[0] += 25
            self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "wait", "its processes still alive")
        self.assertEqual((a.rotated, b.rotated, memwatch._state["rotations"]), ([], [], 0))
        self.assertIn("far tile (stopping) 2 x 100", memwatch.by_pool(mbs, [a, b], [burst]))
        burst.alive = []
        self.t[0] += 5
        self.assertEqual(self.w.step(mbs, total, 8000, [a, b], [burst]), "rotate", "gone: the replacement at once")
        self.assertEqual((len(burst.stops), memwatch._state["rotations"]), (1, 1))
        self.assertEqual(self.w.step({1: 1500, 11: 500}, 2000, 8000, [a, b], [burst]), "ok")
        self.assertFalse(budget.OVER_LIMIT, "under: as before")

    def test_the_hard_hold_reads_each_burst_once(self):
        """Codex r259b-ram P2: the hard hold's snapshot read a burst's `extra` twice; detached between the two reads it
        gave (pool, None), and stop_burst(burst=None) stops whichever burst runs by then (a successor). Each burst is
        read once: the stop names the burst sampled, and a burst read as None is skipped."""
        class Burst:
            name = "far tile"

            def __init__(self, reads):
                self.reads, self.stops = list(reads), []

            @property
            def extra(self):            # (each read the next value: a detach between two reads)
                return self.reads.pop(0) if self.reads else None

            def stop_burst(self, why, burst=None):
                self.stops.append(burst)
                return True

            def draining(self):
                return 0
        x = object()
        racing, gone = Burst([x, None, None]), Burst([None, x, x])
        mbs = {1: 1500, 11: 2900}
        memwatch._state["setting"] = 4.0
        self.w.over_since = self.t[0] - memwatch.HARD_HOLD_S - 1
        self.assertEqual(self.w.step(mbs, 4400, 8000, [_Pool([11])], [racing, gone]), "burst")
        self.assertEqual(racing.stops, [x], "the burst sampled, never None (a wildcard)")
        self.assertEqual(gone.stops, [], "read as None once: not running, skipped")

    def test_the_setting_is_read_with_the_limit(self):
        """Codex r259b-ram P2: the burst room's Auto/manual choice was read from _state after the step, unlocked: a
        live change (set_setting) could pair the old limit with the new setting. Both are read in one locked step."""
        import fast
        memwatch._state.update(limit=4000.0, setting=4.0)
        seen = []
        real_eff = fast.ram_effective_mb

        def eff(*a):                    # (the settings page changes Max RAM to Auto in the middle of the step)
            memwatch._state.update(setting=0.0, limit=24576.0)
            return real_eff(*a)

        def room(*a):
            seen.append(a[-1])
            return 100.0
        with mock.patch.object(fast, "ram_effective_mb", eff), mock.patch.object(fast._ef, "ram_burst_room_mb", room):
            self.w.step({1: 1500, 11: 900}, 2400, 8000, [_Pool([11])])
        self.assertEqual(seen, [False], "the step's limit was the 4 GB setting's: room under it, not Auto's")

    def test_a_refused_replacement_is_not_counted(self):
        """pools.RespawningPool.rotate refuses (False) while a stopped burst drains or its pool is broken: asked
        again at the next check, not after ROTATE_GAP_S."""
        a = _Pool([11])
        a.rotate = lambda why, now=None, **_kw: False
        mbs = {1: 1500, 11: 2900}
        memwatch._state["setting"] = 4.0
        self.assertEqual(self.w.step(mbs, 4400, 8000, [a]), "shed")
        self.t[0] += 25
        self.assertEqual(self.w.step(mbs, 4400, 8000, [a]), "wait")
        self.assertEqual(memwatch._state["rotations"], 0)
        a.rotate = lambda why, now=None, **_kw: True
        self.t[0] += 5
        self.assertEqual(self.w.step(mbs, 4400, 8000, [a]), "rotate")

    def test_a_hung_stopped_burst_holds_the_replacements_back_only_so_long(self):
        """Codex r248b P1-2: the watchdog turned a due replacement into "wait" while ElasticPool.draining() counted
        the stopped burst's live processes of any age, so one hung burst process held every replacement back for good
        (rotate's own DRAIN_BLOCK_S bound never reached). A real ElasticPool, its stopped burst's process alive (a
        stand-in, never ending): held back within DRAIN_BLOCK_S of the stop, the replacement after it."""
        import multiprocessing
        import time
        import pools
        burst = pools.ElasticPool("far tile", 1, 2, mp_context=multiprocessing.get_context("spawn"), idle_s=0)
        self.addCleanup(burst.shutdown)
        proc = mock.Mock(pid=4343, _popen=mock.Mock(returncode=None))
        stopped = mock.Mock(_state=pools.SHUT, _procs_now=lambda: [proc], _alive=lambda: 1)   # (shut, its process alive)
        entry = pools._Stop(stopped, burst, time.monotonic())
        with pools._L:
            pools._draining.append(entry)
            burst.inflight = 1          # (the job that process runs: the pool's own count, pools.py rule 2)

        def forget():
            with pools._L:
                if entry in pools._draining:
                    pools._draining.remove(entry)
        self.addCleanup(forget)
        a = _Pool([11])
        mbs = {1: 1500, 11: 2900, 4343: 100}
        memwatch._state["setting"] = 4.0
        self.assertEqual(self.w.step(mbs, 4500, 8000, [a], [burst]), "shed")
        self.t[0] += 25
        self.assertEqual(self.w.step(mbs, 4500, 8000, [a], [burst]), "wait", "stopped just now: held back")
        self.assertEqual(a.rotated, [])
        entry.since = time.monotonic() - pools.DRAIN_BLOCK_S - 1      # (stopped past the bound: taken for hung)
        self.t[0] += 5
        self.assertEqual(self.w.step(mbs, 4500, 8000, [a], [burst]), "rotate", "not held back for good")
        self.assertEqual(len(a.rotated), 1)
        self.assertEqual(burst.draining_pids(), [4343], "still named in the memory lines while alive")
        self.assertEqual(burst.inflight, 1, "and its job still in flight: no expiry takes it out of the count")

    def test_gate_hysteresis(self):
        """budget.OVER_LIMIT (Codex r248a P1-3): on at two checks running at or over the limit, off only under 97 %
        of it; relaxed after GATE_RELAX_S on."""
        g = memwatch._Gate()
        lim = 10000.0
        self.assertEqual(g.step(lim, 10100, lim, 0), (False, False), "one check over: not yet")
        self.assertEqual(g.step(lim, 9990, lim, 5), (False, False))
        self.assertEqual(g.step(lim, 10100, lim, 10), (False, False), "over, under, over: still not two running")
        self.assertEqual(g.step(lim, 10000, lim, 15), (True, False), "two running: on")
        self.assertEqual(g.step(lim, 9990, lim, 20), (True, False), "just under: kept (one check let the backlog go)")
        self.assertEqual(g.step(lim, 9701, lim, 25), (True, False))
        self.assertEqual(g.step(lim, 9699, lim, 30), (False, False), "3 % under: off")
        self.assertEqual(g.step(lim, 10100, lim, 35), (False, False), "and two checks to come back on")
        self.assertEqual(g.step(lim, 10100, lim, 40), (True, False))
        self.assertEqual(g.step(lim, 10100, lim, 40 + memwatch.GATE_RELAX_S - 1), (True, False))
        self.assertEqual(g.step(lim, 10100, lim, 40 + memwatch.GATE_RELAX_S), (True, True),
                         "on that long without getting under: relaxed, not kept at one job for good")
        self.assertEqual(g.step(lim, 9000, lim, 999), (False, False))
        self.assertEqual(g.step(lim, 10100, lim, 1004), (False, False))
        self.assertEqual(g.step(lim, 10100, lim, 1009), (True, False), "a new time over: one job at a time again")
        self.assertEqual(g.step(0.0, 10100, 0.0, 1014), (False, False), "no limit: off")

    def test_gate_flags_follow_the_checks(self):
        a = _Pool([11])
        mbs = {1: 1500, 11: 2900}
        memwatch._state["setting"] = 4.0
        self.w.step(mbs, 4400, 8000, [a])
        self.assertFalse(budget.OVER_LIMIT, "the first check over the limit")
        self.t[0] += 5
        self.w.step(mbs, 4400, 8000, [a])
        self.assertEqual((budget.OVER_LIMIT, budget.GATE_RELAXED), (True, False))
        self.t[0] += 5
        self.w.step(mbs, 3950, 8000, [a])
        self.assertTrue(budget.OVER_LIMIT, "just under the limit: kept")
        self.t[0] += memwatch.GATE_RELAX_S
        self.w.step(mbs, 4400, 8000, [a])
        self.assertEqual((budget.OVER_LIMIT, budget.GATE_RELAXED), (True, True))
        self.t[0] += 5
        self.w.step(mbs, 3000, 8000, [a])
        self.assertEqual((budget.OVER_LIMIT, budget.GATE_RELAXED), (False, False))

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
            with memwatch._lock:                    # (32 GB is the highest choice: the next test)
                memwatch._state.update(limit=24576.0, setting=24.0, eff=24576.0, avail=None)
            with mock.patch.object(budget, "total_gb", return_value=64.0):
                self.assertIn("is too low for this place", memwatch.too_low())
        finally:
            with memwatch._lock:
                memwatch._state.clear()
                memwatch._state.update(saved)

    def _run(self, total, avail, n, setting=None, limit=None):
        """n checks CHECK_S apart, the server at total MB in one process whose pool is never replaced (a backlog)."""
        if limit is not None:
            memwatch._state.update(limit=limit, setting=setting, tooLow=False)
        for _ in range(n):
            self.w.step({1: total}, total, avail, [_Pool([1], inflight=5)])
            self.t[0] += memwatch.CHECK_S

    MINUTES_5 = 60          # checks

    def test_caches_filling_the_limit_are_not_too_low(self):
        """One check over the limit, then minutes at 92 % of it (the caches fill it: a shed is asked from 90 %): the
        time counted ran on down to 90 %, so the player was told to raise Max RAM after 5 s over it, a 48 GB one too."""
        for gb, ram in ((0.0, 64.0), (48.0, 64.0)):
            with self.subTest(setting=gb), mock.patch.object(budget, "total_gb", return_value=ram):
                self.w = memwatch._Watch(clock=lambda: self.t[0])
                limit = budget.limit_mb(setting=gb)
                self._run(limit + 100, 20000, 1, gb, limit)
                self._run(0.92 * limit, 20000, self.MINUTES_5)
                self.assertEqual(memwatch.too_low(), "")
                self._run(limit + 100, 20000, self.MINUTES_5)
                self.assertNotEqual(memwatch.too_low(), "", "really over it for minutes: said")

    def test_a_short_pc_is_named_however_little_it_lacks(self):
        """The PC short of free memory by less than a tenth of the limit: the limit in force is what the server
        holds less what is missing, at these settings and at a higher one alike, so the note must not ask for one."""
        import fast
        budget.LOW_FREE_GB = 3.0
        reserve = 3e9 / 2 ** 20
        with mock.patch.object(budget, "total_gb", return_value=64.0):
            for gb, total in ((0.0, 25000.0), (0.0, 27000.0), (24.0, 25000.0), (48.0, 46000.0)):
                with self.subTest(setting=gb, total=total):
                    self.w = memwatch._Watch(clock=lambda: self.t[0])
                    self._run(total, 2000, self.MINUTES_5, gb, budget.limit_mb(setting=gb))
                    self.assertLess(fast.ram_effective_mb(budget.limit_mb(setting=48.0), total, 2000, reserve), total,
                                    "over the highest limit too")
                    self.assertIn("low on free memory", memwatch.too_low())
                    self.assertNotIn("raise it", memwatch.too_low())

    def test_the_highest_limit_is_not_asked_to_be_raised(self):
        """GitHub #1695: at the last choice (32 GB), or at 90 % of the RAM, there is nothing higher to pick."""
        for gb, ram, highest in ((32.0, 64.0, True), (48.0, 64.0, True), (48.0, 32.0, True), (24.0, 24.0, True),
                                 (24.0, 64.0, False), (24.0, 32.0, False), (0.0, 64.0, False), (0.0, 32.0, False)):
            with self.subTest(setting=gb, ram=ram), mock.patch.object(budget, "total_gb", return_value=ram):
                self.w = memwatch._Watch(clock=lambda: self.t[0])
                limit = budget.limit_mb(setting=gb)
                self._run(limit + 1000, 8000, self.MINUTES_5, gb, limit)
                msg = memwatch.too_low()
                self.assertEqual("highest limit" in msg, highest, msg)
                self.assertEqual("raise it" in msg, not highest, msg)

    def test_the_highest_choice_is_the_settings_pages(self):
        import re
        lua = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "mod", "beamng_earth", "lua", "ge",
                           "extensions", "beamngEarth", "settings.lua")
        with open(lua, encoding="utf-8") as f:
            values = re.search(r"maxRamGb = \{ kind = 'enum'.*?values = \{([^}]*)\}", f.read()).group(1)
        self.assertEqual(max(float(v) for v in re.findall(r"'(\d+)'", values)), memwatch.MAX_SETTING_GB)

    def test_a_changed_limit_starts_the_note_anew(self):
        """24 GB -> 48 GB with the server at 25: until the next check the old limit in force was read against the new
        setting ("held to 24.0 GB of its Max RAM (48 GB)"); 16 -> 24 with it at 22.5: "too low" stayed for good."""
        with mock.patch.object(budget, "total_gb", return_value=64.0), \
                mock.patch.dict(os.environ, {budget.SETTING_ENV: ""}), \
                mock.patch.object(memwatch, "start", return_value=True):
            for old, new, total in ((24.0, 48.0, 25500.0), (16.0, 24.0, 22500.0)):
                with self.subTest(old=old, new=new):
                    self.w = memwatch._Watch(clock=lambda: self.t[0])
                    self._run(total, 15000, self.MINUTES_5, old, budget.limit_mb(setting=old))
                    self.assertIn("raise it", memwatch.too_low())
                    memwatch.set_setting(new)
                    self.assertEqual(memwatch.too_low(), "", "at once")
                    self.assertFalse(memwatch.status()["tooLow"])
                    self._run(total, 15000, self.MINUTES_5)
                    self.assertEqual(memwatch.too_low(), "", "and under the new limit: not said")
            # still over the new limit: said after TOO_LOW_S of its own
            self.w = memwatch._Watch(clock=lambda: self.t[0])
            self._run(26000.0, 15000, self.MINUTES_5, 12.0, budget.limit_mb(setting=12.0))
            memwatch.set_setting(16.0)
            self._run(26000.0, 15000, int(memwatch.TOO_LOW_S / memwatch.CHECK_S))
            self.assertEqual(memwatch.too_low(), "")
            self._run(26000.0, 15000, 1)
            self.assertIn("Max RAM (16 GB) is too low", memwatch.too_low())

    def test_a_limit_changed_during_a_check(self):
        """The check under way when the limit changes was made for the old one: its verdict is not published."""
        import fast
        memwatch._state.update(limit=4000.0, setting=4.0)
        self._run(5000, 8000, self.MINUTES_5)
        self.assertTrue(memwatch.status()["tooLow"])
        real = fast.ram_effective_mb

        def eff(*a):
            memwatch.set_setting(24.0)
            return real(*a)
        with mock.patch.dict(os.environ, {budget.SETTING_ENV: ""}), \
                mock.patch.object(budget, "total_gb", return_value=64.0), \
                mock.patch.object(memwatch, "start", return_value=True), \
                mock.patch.object(fast, "ram_effective_mb", eff):
            self._run(5000, 8000, 1)
            self.assertEqual(memwatch.too_low(), "")
            self.assertEqual(memwatch.status()["effMB"], 24576)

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

    def test_pool_report_groups_shared_names_and_breaks_ties_stably(self):
        me = os.getpid()
        a, b, c = _Pool([me, me + 1]), _Pool([me + 2]), _Pool([me + 2, me + 3])
        a.name = c.name = "far"
        b.name = "road"
        burst = mock.Mock()
        burst.name = "far"
        burst.draining_pids.return_value = [me + 1, me + 4]
        mbs = {me: 300, me + 1: 99.5, me + 2: 300, me + 3: 200.5, me + 4: 300, me + 5: 300}
        self.assertEqual(memwatch.by_pool(mbs, [a, b, c], [burst]),
                         "main 300, far 2 x 200 max = 300, far (stopping) 300, road 300, other 300")
        burst.draining_pids.assert_called_once_with()
        self.w.step(mbs, 1500, 8000, [a, b, c])
        self.assertEqual(list(budget.POOL_MB.items()), [("far", 300), ("road", 300)])

    def test_gate_release_and_pressure_clock_have_distinct_thresholds(self):
        p = _Pool([11], inflight=2)
        for dt, total in ((0, 4000), (5, 4000), (5, 3880)):
            self.t[0] += dt
            self.w.step({11: total}, total, 8000, [p])
        self.assertTrue(budget.OVER_LIMIT)
        self.w.step({11: 3600}, 3600, 8000, [p])
        self.assertFalse(budget.OVER_LIMIT)
        self.assertEqual(self.w.over_since, 1000.0)
        self.w.step({11: 3599}, 3599, 8000, [p])
        self.assertIsNone(self.w.over_since)


if __name__ == "__main__":
    unittest.main()


class OlderModuleTest(unittest.TestCase):
    """The readings keep the module they were checked with (fast.process_api, fast.host_memory_api), whatever a test puts
    in fast._ef; an off watchdog asks nothing of the module."""

    def test_counted_whole_without_the_kernel(self):
        import fast
        with mock.patch.object(fast, "_ef", object()), mock.patch.object(budget, "swap_weight", return_value=1.0):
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
