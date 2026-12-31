"""budget.py: the small-machine profile (a Steam Deck: 8.2 GB of server caches next to the game, the game killed by
the system's out-of-memory guard, 2026-10-20)."""
import itertools
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import budget  # noqa: E402
import dem  # noqa: E402
import imagery  # noqa: E402
import mapdata  # noqa: E402
import roadwidth  # noqa: E402
import seacarve  # noqa: E402


def keep_cip(case):
    """cip's sizes as they are now, back after the test case (budget.apply lowers them)."""
    import cip
    for name in ("DECODED_MB", "TILES_MB"):
        case.addCleanup(setattr, cip, name, getattr(cip, name))


class BudgetTest(unittest.TestCase):
    def setUp(self):
        import copy
        import farfield
        keep_cip(self)
        self.saved = (dem.MEM_TILES, imagery.MEM_TILES, mapdata.MEM_MB, seacarve.MEM_CELLS, roadwidth.WALL_CELLS)
        self.fin = (imagery.MEM_FINISHED_MB, imagery.MEM_DECODED)
        self.far = (copy.deepcopy(farfield.K_TABLE), copy.deepcopy(farfield.TEX_DEFAULT))
        # (the tiers by the RAM these tests mock, whatever tier or limit the runner forces: BNGE_BUDGET, the Max RAM)
        p = mock.patch.dict(os.environ, {"BNGE_BUDGET": "", budget.SETTING_ENV: ""})
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        import farfield
        dem.MEM_TILES, imagery.MEM_TILES, mapdata.MEM_MB, seacarve.MEM_CELLS, roadwidth.WALL_CELLS = self.saved
        imagery.MEM_FINISHED_MB, imagery.MEM_DECODED = self.fin
        farfield.K_TABLE.clear(), farfield.K_TABLE.update(self.far[0])
        farfield.TEX_DEFAULT.clear(), farfield.TEX_DEFAULT.update(self.far[1])

    def test_profile_by_ram(self):
        with mock.patch.dict(os.environ, {"BNGE_BUDGET": ""}):
            self.assertTrue(budget.small(14.5), "a Steam Deck")
            self.assertFalse(budget.small(64.0), "a desktop")
            self.assertFalse(budget.small(None) and budget.total_gb() is None, "unknown RAM: desktop")
        with mock.patch.dict(os.environ, {"BNGE_BUDGET": "small"}):
            self.assertTrue(budget.small(64.0))
        with mock.patch.dict(os.environ, {"BNGE_BUDGET": "desktop"}):
            self.assertFalse(budget.small(8.0))

    def test_road_processes_by_threads_and_memory(self):
        self.assertEqual(budget.road_processes(16, 62.0), 4)
        self.assertEqual(budget.road_processes(24, 64.0), 6)     # (20+ threads, 32+ GB)
        self.assertEqual(budget.road_processes(24, 24.0), 4)     # (not the memory for six)
        self.assertEqual(budget.road_processes(12, 16.0), 3)     # (16 GB: not four ~1.5 GB processes)
        self.assertEqual(budget.road_processes(8, 16.0), 3)
        self.assertEqual(budget.road_processes(6, 16.0), 2)
        self.assertEqual(budget.road_processes(16, 8.0), 2)

    def test_small_caches(self):
        with mock.patch.object(budget, "total_gb", return_value=64.0):     # (Auto's cap: the desktop sizes)
            self.assertFalse(budget.apply(False))
        # (the desktop sizes stay, the decoded DEM tiles at most dem.PACKED_MEM_TILES with the packed mirror)
        self.assertEqual(dem.MEM_TILES, min(self.saved[0], dem.PACKED_MEM_TILES) if dem.MIRROR_ZSTD else self.saved[0],
                         "the desktop sizes stay")
        dem.MEM_TILES = self.saved[0]
        with mock.patch.object(budget, "total_gb", return_value=64.0), mock.patch.object(dem, "MIRROR_ZSTD", False):
            budget.apply(False)
        self.assertEqual(dem.MEM_TILES, self.saved[0], "memory-mapped .npy tiles: shared, the desktop's 512")
        dem.MEM_TILES = self.saved[0]
        with mock.patch.object(budget, "total_gb", return_value=64.0), mock.patch.object(dem, "MIRROR_ZSTD", True):
            budget.apply(False)
        self.assertEqual(dem.MEM_TILES, dem.PACKED_MEM_TILES, "packed tiles: each process's own")
        with mock.patch.object(budget, "total_gb", return_value=14.5):     # (a Steam Deck: not a lean tier)
            self.assertTrue(budget.apply(True))
        self.assertEqual((dem.MEM_TILES, roadwidth.WALL_CELLS, mapdata.MEM_MB),
                         (budget.SMALL_DEM_TILES, budget.SMALL_WALL_CELLS, budget.SMALL_MAPDATA_MB))
        self.assertEqual((imagery.MEM_TILES, seacarve.MEM_CELLS), (self.saved[1], self.saved[3]),
                         "these keep theirs (smaller, they thrashed)")
        self.assertGreaterEqual(mapdata.MEM_MB, 128, "a road tile's cells fit (Baltimore's: ~124 MB)")
        d = dem.Dem(os.path.join(os.path.dirname(__file__), "_no_cache"), fetcher=mock.Mock())
        self.assertEqual(d.mem_tiles, budget.SMALL_DEM_TILES, "read when the cache is made")

    def test_cip_sizes(self):
        """CIP's decoded sections and its cells' files: small on every small tier, a desktop's stay."""
        import cip
        import pmtiles
        self.addCleanup(setattr, pmtiles, "MEM_TILES_MB", pmtiles.MEM_TILES_MB)
        was = cip.DECODED_MB, cip.TILES_MB = 96, 96      # (the module's own; another test's budget.apply may have run)
        rd = object.__new__(cip.Reader)
        self.assertEqual(rd._mem_mb(), pmtiles.MEM_TILES_MB, "a desktop: as the other readers")
        for gb in (24.0, 32.0, 64.0):
            with mock.patch.object(budget, "total_gb", return_value=gb):
                self.assertFalse(budget.apply())
            self.assertEqual((cip.DECODED_MB, cip.TILES_MB), was, gb)
        for gb, tier in ((14.8, "small"), (8.3, "lean"), (4.1, "emergency")):
            cip.DECODED_MB, cip.TILES_MB = was
            with mock.patch.object(budget, "total_gb", return_value=gb):
                self.assertTrue(budget.apply())
            self.assertEqual(budget.TIER, tier)
            self.assertEqual((cip.DECODED_MB, cip.TILES_MB), (budget.SMALL_CIP_DECODED_MB, budget.SMALL_CIP_TILES_MB))
            self.assertEqual(rd._mem_mb(), budget.SMALL_CIP_TILES_MB)
        self.assertEqual((budget.SMALL_CIP_DECODED_MB, budget.SMALL_CIP_TILES_MB), (16, 8))

    def test_small_finished_imagery(self):
        """The finished imagery pyramid's memory by the RAM on a small machine (a Steam Deck: ~58 MB of its JPEGs,
        96 decoded, for the desktop's 160 MB and 384), the desktop's kept."""
        with mock.patch.object(budget, "total_gb", return_value=64.0):
            self.assertFalse(budget.apply(False))
        self.assertEqual((imagery.MEM_FINISHED_MB, imagery.MEM_DECODED), self.fin)
        with mock.patch.object(budget, "total_gb", return_value=14.5):
            self.assertTrue(budget.apply(True))
        self.assertEqual(imagery.MEM_FINISHED_MB, 58)
        self.assertEqual(imagery.MEM_DECODED, budget.SMALL_FIN_DECODED)
        imagery.MEM_FINISHED_MB = self.fin[0]
        with mock.patch.object(budget, "total_gb", return_value=4.0), mock.patch.object(budget, "LEAN_ON", False):
            budget.apply(True)
        self.assertEqual(imagery.MEM_FINISHED_MB, budget.SMALL_FIN_MB, "at least this (the lean tiers off)")
        im = imagery.Imagery(os.path.join(os.path.dirname(__file__), "_no_cache"), fetcher=mock.Mock())
        self.assertEqual(im.mem_finished, budget.SMALL_FIN_MB * 1_000_000, "read when the cache is made")
        im.close()

    def test_desktop_map_data_follows_the_limit(self):
        """A desktop's decoded map data a process by its RAM limit: 384 MB at the 24 GB cap (a 48 GB PC's Auto), 256
        where the RAM is not known, as before; below the cap the limit's 160-383 MB, lifted to the small tier's 384
        (tq473 knee, 2026-12-10: the desktop tier never keeps less than the small one)."""
        for gb, mb in ((48.0, 384), (None, 256)):
            mapdata.MEM_MB = self.saved[2]
            with mock.patch.object(budget, "total_gb", return_value=gb):
                self.assertFalse(budget.apply(False))
            self.assertEqual(mapdata.MEM_MB, mb, gb)
        mapdata.MEM_MB = self.saved[2]
        with mock.patch.object(budget, "total_gb", return_value=24.0):
            budget.apply(False)
        self.assertEqual(mapdata.MEM_MB, budget.SMALL_MAPDATA_MB, "a 24 GB PC: the limit's 214 MB lifted to the small tier's")


class ProfileCopiesTest(unittest.TestCase):
    def test_both_crates_have_the_same_profile(self):
        """membudget/profile.rs is in two crates, earthfast and the Rust world server library: one text."""
        native = Path(__file__).resolve().parents[2] / "native"
        a, b = ((native / crate / "src/membudget/profile.rs").read_text(encoding="utf-8")
                for crate in ("earthfast", "world-server"))
        self.assertEqual(a, b)


class LeanTierTest(unittest.TestCase):
    """The lean memory tiers (2026-11-12, "also check for machines with 8gb or even 4gb of ram"): an 8 GB PC's
    server in four processes with smaller caches and a coarser far field, a 4 GB one smaller still."""

    def setUp(self):
        import copy
        import farfield
        import pmtiles
        import rangeread
        import roads
        keep_cip(self)
        self.mods = [(m, n, getattr(m, n)) for m, n in (
            (dem, "MEM_TILES"), (imagery, "MEM_TILES"), (imagery, "MEM_FINISHED_MB"), (imagery, "MEM_DECODED"),
            (mapdata, "MEM_MB"), (seacarve, "MEM_CELLS"), (roadwidth, "WALL_CELLS"), (pmtiles, "MEM_TILES_MB"),
            (rangeread, "MEM_BYTES"), (roads, "FACTS_MEM_KEPT"),
            (budget, "SHED_MB"), (budget, "ROTATE_MB"), (budget, "TIER"), (budget, "LOW_FREE_GB"),
            (budget, "TREE_MB"))]
        self.far = (copy.deepcopy(farfield.K_TABLE), copy.deepcopy(farfield.TEX_DEFAULT))
        p = mock.patch.dict(os.environ, {"BNGE_BUDGET": "", "BNGE_SHED_MB": "", "BNGE_ROTATE_MB": "",
                                         "BNGE_DEM_MEM_TILES": "", "BNGE_MAPDATA_MB": ""})
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        import farfield
        for m, n, v in self.mods:
            setattr(m, n, v)
        farfield.K_TABLE.clear(), farfield.K_TABLE.update(self.far[0])
        farfield.TEX_DEFAULT.clear(), farfield.TEX_DEFAULT.update(self.far[1])

    def test_mapdata_mb_env_is_an_ab_knob_only(self):
        """tq473 commit 2: BNGE_MAPDATA_MB sets mapdata.MEM_MB; unset (or empty) the tier's value is untouched, the
        same as with the knob never read."""
        for gb in (64.0, 14.5):
            mapdata.MEM_MB = self.mods[4][2]
            with mock.patch.object(budget, "total_gb", return_value=gb):
                budget.apply(gb < 20)
            plain = mapdata.MEM_MB
            mapdata.MEM_MB = self.mods[4][2]
            with mock.patch.object(budget, "total_gb", return_value=gb), \
                    mock.patch.dict(os.environ, {"BNGE_MAPDATA_MB": ""}):
                budget.apply(gb < 20)
            self.assertEqual(mapdata.MEM_MB, plain, gb)
            mapdata.MEM_MB = self.mods[4][2]
            with mock.patch.object(budget, "total_gb", return_value=gb), \
                    mock.patch.dict(os.environ, {"BNGE_MAPDATA_MB": "777"}):
                budget.apply(gb < 20)
            self.assertEqual(mapdata.MEM_MB, 777, gb)

    def test_mapdata_mb_malformed_is_ignored(self):
        """tq473 fix 2 (Codex P2): a non-integer or non-positive BNGE_MAPDATA_MB keeps the tier's value, no crash."""
        with mock.patch.object(budget, "total_gb", return_value=64.0):
            mapdata.MEM_MB = self.mods[4][2]
            budget.apply(False)
            plain = mapdata.MEM_MB
            for v in ("abc", "1.5", "-5", "0", " ", "12MB"):
                mapdata.MEM_MB = self.mods[4][2]
                with mock.patch.dict(os.environ, {"BNGE_MAPDATA_MB": v}):
                    budget.apply(False)
                self.assertEqual(mapdata.MEM_MB, plain, v)

    def test_mapdata_mb_per_tier_pinned(self):
        """tq473 knee (PC 160/256/384/512, Deck ABBA): the small tier keeps 384 MB of decoded map-data layers from 14 GB of RAM (13-14 GB: 160); the
        lean tiers stay as they were and the desktop tier never keeps less than the small tier (Codex P3: by the
        automatic profile selection, the environment the runner has set out of the way, the 13 GB boundary)."""
        got = {}
        env = {"BNGE_BUDGET": "", "BNGE_MAX_RAM_GB": "", "BNGE_LEAN": "on", "BNGE_MAPDATA_MB": "", "BNGE_LOW_FREE_GB": "", "BNGE_TREE_MB": ""}
        for gb in (5.0, 8.3, 12.5, 12.99, 13.0, 13.5, 13.99, 14.0, 14.5, 19.0, 20.0, 24.0, 32.0, 64.0):
            mapdata.MEM_MB = self.mods[4][2]
            with mock.patch.dict(os.environ, env), mock.patch.object(budget, "total_gb", return_value=gb), \
                    mock.patch.object(budget, "LEAN_ON", True), mock.patch.object(budget, "LIMIT_MB", 0.0):
                budget.apply()          # (the profile by the RAM itself: small() decides)
            got[gb] = mapdata.MEM_MB
        self.assertEqual((budget.SMALL_MAPDATA_MB, budget.TINY_MAPDATA_MB, budget.LEAN_MAPDATA_MB,
                          budget.EMERGENCY_MAPDATA_MB), (384, 128, 128, 96))
        self.assertEqual((got[5.0], got[8.3], got[12.5], got[12.99]), (96, 128, 128, 128),
                         "emergency, lean, tiny: unchanged")
        self.assertEqual((got[13.0], got[13.5], got[13.99]), (160, 160, 160), "13-14 GB: today's value (unmeasured)")
        self.assertEqual((got[14.0], got[14.5], got[19.0]), (384, 384, 384),
                         "from 14 GB (a Steam Deck, a 16 GB PC): the small tier")
        self.assertEqual((budget.SMALL_BIG_GB, budget.SMALL_LOW_MAPDATA_MB), (14.0, 160))
        for gb, want in ((None, 160), (64.0, 384)):         # (BNGE_BUDGET=small forced: unknown RAM / a big PC)
            mapdata.MEM_MB = self.mods[4][2]
            with mock.patch.dict(os.environ, dict(env, BNGE_BUDGET="small", BNGE_LOW_FREE_GB="", BNGE_TREE_MB="")), \
                    mock.patch.object(budget, "total_gb", return_value=gb), mock.patch.object(budget, "LEAN_ON", True), \
                    mock.patch.object(budget, "LIMIT_MB", 0.0):
                budget.apply()
            self.assertEqual(mapdata.MEM_MB, want, ("forced small", gb))
        for gb in (20.0, 24.0, 32.0, 64.0):
            self.assertGreaterEqual(got[gb], got[14.5], "the desktop tier keeps at least the small tier's (%s GB)" % gb)
        self.assertTrue(got[5.0] <= got[8.3] <= got[12.5] <= got[13.5] <= got[14.5], got)

    def test_tier_by_ram(self):
        self.assertEqual(budget.tier(64.0), "desktop")
        self.assertEqual(budget.tier(14.5), "small", "a Steam Deck")
        self.assertEqual(budget.tier(12.5), "small", "a 12 GB PC: the small profile's tiny sizes")
        self.assertEqual(budget.tier(8.3), "lean", "an 8 GB PC")
        self.assertEqual(budget.tier(7.6), "lean")
        self.assertEqual(budget.tier(6.3), "lean", "a 6 GB PC")
        self.assertEqual(budget.tier(4.1), "emergency", "a 4 GB PC")
        self.assertTrue(budget.small(8.3) and budget.lean(8.3) and budget.lean(4.1) and not budget.lean(14.5))
        with mock.patch.object(budget, "LEAN_ON", False):
            self.assertEqual(budget.tier(4.1), "small", "BNGE_LEAN=off: the small profile as before")
        with mock.patch.dict(os.environ, {"BNGE_BUDGET": "lean"}):
            self.assertEqual(budget.tier(64.0), "lean")
            self.assertTrue(budget.small(64.0))
        with mock.patch.dict(os.environ, {"BNGE_BUDGET": "emergency"}):
            self.assertEqual(budget.tier(64.0), "emergency")
        with mock.patch.dict(os.environ, {"BNGE_BUDGET": "desktop"}):
            self.assertEqual(budget.tier(4.0), "desktop")
            self.assertFalse(budget.small(4.0))

    def _apply(self, gb):
        with mock.patch.object(budget, "total_gb", return_value=gb):
            return budget.apply()

    def test_lean_sizes(self):
        import farfield
        import pmtiles
        import rangeread
        k0, tex0 = dict(farfield.K_TABLE[64]), farfield.TEX_DEFAULT[64]
        self.assertTrue(self._apply(8.3))
        self.assertEqual(budget.TIER, "lean")
        self.assertEqual((budget.SHED_MB, budget.ROTATE_MB), (budget.LEAN_SHED_MB, budget.LEAN_ROTATE_MB))
        self.assertEqual((dem.MEM_TILES, mapdata.MEM_MB, roadwidth.WALL_CELLS),
                         (budget.LEAN_DEM_TILES, budget.LEAN_MAPDATA_MB, budget.LEAN_WALL_CELLS))
        self.assertGreaterEqual(mapdata.MEM_MB, 128, "a road tile's cells fit (Baltimore's: ~124 MB)")
        self.assertEqual((imagery.MEM_TILES, pmtiles.MEM_TILES_MB, rangeread.MEM_BYTES, seacarve.MEM_CELLS),
                         (budget.LEAN_IMAGERY_TILES, budget.LEAN_PMTILES_MB, budget.LEAN_RANGEREAD_MB * 2 ** 20,
                          budget.LEAN_SEA_CELLS))
        self.assertLessEqual(imagery.MEM_FINISHED_MB, budget.LEAN_FIN_MB)
        self.assertAlmostEqual(farfield.K_TABLE[64][1], k0[1] * budget.LEAN_FAR_K)
        self.assertEqual(farfield.TEX_DEFAULT[64], tuple(min(t, budget.LEAN_FAR_TEX) for t in tex0))

    def test_emergency_sizes(self):
        import farfield
        k0 = dict(farfield.K_TABLE[64])
        self.assertTrue(self._apply(4.1))
        self.assertEqual(budget.TIER, "emergency")
        self.assertEqual((budget.SHED_MB, budget.ROTATE_MB),
                         (budget.EMERGENCY_SHED_MB, budget.EMERGENCY_ROTATE_MB))
        self.assertEqual((dem.MEM_TILES, mapdata.MEM_MB), (budget.EMERGENCY_DEM_TILES, budget.EMERGENCY_MAPDATA_MB))
        self.assertAlmostEqual(farfield.K_TABLE[64][1], k0[1] * budget.EMERGENCY_FAR_K)
        self.assertEqual(max(farfield.TEX_DEFAULT[64]), budget.EMERGENCY_FAR_TEX)

    def test_lean_off_keeps_the_tiny_sizes(self):
        with mock.patch.object(budget, "LEAN_ON", False):
            self.assertTrue(self._apply(8.3))
        self.assertEqual(budget.TIER, "small")
        self.assertEqual((dem.MEM_TILES, mapdata.MEM_MB, budget.SHED_MB),
                         (budget.TINY_DEM_TILES, budget.TINY_MAPDATA_MB, budget.TINY_SHED_MB))

    def test_a_small_machine_unchanged(self):
        self.assertTrue(self._apply(14.5))
        self.assertEqual(budget.TIER, "small")
        self.assertEqual((dem.MEM_TILES, budget.SHED_MB), (budget.SMALL_DEM_TILES, budget.SMALL_SHED_MB))

    def test_memory_notice(self):
        self.assertIsNone(budget.memory_notice(16.5))
        self.assertIsNone(budget.memory_notice(64.0))
        head, text = budget.memory_notice(8.3)
        self.assertEqual(head, "Low memory")
        self.assertIn("8 GB", text)
        self.assertIn("16 GB", text, "what the game asks for")
        head, text = budget.memory_notice(4.1)
        self.assertEqual(head, "Not enough memory")
        self.assertIn("4 GB", text)
        self.assertIn("close every other program", text)
        with mock.patch.object(budget, "LEAN_ON", False):
            self.assertIsNone(budget.memory_notice(4.1), "BNGE_LEAN=off: no notice either")


class MallocTest(unittest.TestCase):
    """budget._malloc_small: glibc's sizes set and the trims' interval by tier; nothing elsewhere."""

    def run_it(self, platform, *a):
        libc, started = mock.Mock(), []
        with mock.patch.object(budget, "_trimming", False), mock.patch.object(budget, "_trim_small", False), \
                mock.patch.object(budget, "_libc", lambda: libc), \
                mock.patch.object(sys, "platform", platform), \
                mock.patch("threading.Thread", lambda **k: started.append(k["target"]) or mock.Mock()):
            budget._malloc_small(*a)
        return libc, started

    def test_linux(self):
        for small, sizes, every in ((True, [(-8, 2), (-1, 16 << 20), (-3, 2 << 20)], 5.0), (False, [(-8, 2)], 20.0)):
            libc, started = self.run_it("linux", small)
            self.assertEqual([c.args for c in libc.mallopt.call_args_list], sizes)
            slept = []

            def sleep(s):
                slept.append(s)
                if len(slept) > 2:
                    raise SystemExit
            cpu = itertools.count(1.0)
            with mock.patch("time.sleep", sleep), mock.patch("time.process_time", lambda: next(cpu)), \
                    self.assertRaises(SystemExit):
                started[0]()
            self.assertEqual((slept, libc.malloc_trim.call_count), ([every] * 3, 2))

    def test_an_idle_process_is_not_trimmed(self):
        """Small tiers: after TRIM_CPU_S of work since the last trim, added up over the waits, and once after that."""
        for small, want in ((True, [1, 2, 4, 5, 6, 7]), (False, list(range(1, 10)))):
            libc, started = self.run_it("linux", small)
            used = [0.0, 1.0, 1.0, 1.02, 1.06, 1.08, 3.0, 3.0, 3.0, 3.01]      # (the CPU time at each wait's end)
            at, trims = [0], []
            libc.malloc_trim.side_effect = lambda _n: trims.append(at[0])

            def sleep(_s):
                at[0] += 1
                if at[0] == len(used):
                    raise SystemExit
            with mock.patch("time.sleep", sleep), mock.patch("time.process_time", lambda: used[at[0]]), \
                    self.assertRaises(SystemExit):
                started[0]()
            self.assertEqual(trims, want)

    def test_windows(self):
        libc, started = self.run_it("win32")
        self.assertFalse(libc.mock_calls or started)

    def test_the_tier_is_passed_on(self):
        import subprocess
        code = "import budget; got = []; budget._malloc_small = got.append; budget.apply(%s); print(got == [%s])"
        for small in (True, False):
            out = subprocess.run([sys.executable, "-c", code % (small, small)], capture_output=True, text=True,
                                 cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            self.assertEqual(out.stdout.strip(), "True", out.stderr[-500:])


class CgroupMemoryTest(unittest.TestCase):
    """budget.free_gb / total_gb under a cgroup v2 memory limit (a container, the low-memory tests' capped scopes):
    the room under the limit counts when smaller than the machine's."""

    def _tree(self, limits):
        import tempfile
        root = tempfile.mkdtemp(prefix="cgtest_")
        self.addCleanup(__import__("shutil").rmtree, root, True)
        base = os.path.join(root, "sys", "fs", "cgroup")
        d = base
        for name, mx, cur, inactive in limits:
            d = os.path.join(d, name)
            os.makedirs(d)
            for f, text in (("memory.max", mx + "\n"), ("memory.current", f"{cur}\n"),
                            ("memory.stat", f"anon {cur}\ninactive_file {inactive}\n")):
                with open(os.path.join(d, f), "w") as fh:
                    fh.write(text)
        return d, base

    def test_tightest_limit(self):
        d, base = self._tree([("user.slice", "max", 9_000_000_000, 0),
                              ("app.slice", "4000000000", 3_000_000_000, 500_000_000),
                              ("run.scope", "1500000000", 1_400_000_000, 100_000_000)])
        self.assertAlmostEqual(budget.cgroup_limit_gb(d, base), 1.5)
        # run.scope: 1.5 - 1.4 + 0.1 inactive cache = 0.2 GB; app.slice 4 - 3 + 0.5 = 1.5: the tighter wins
        self.assertAlmostEqual(budget.cgroup_free_gb(d, base), 0.2)

    def test_unlimited(self):
        d, base = self._tree([("user.slice", "max", 9_000_000_000, 0), ("run.scope", "max", 1_000_000_000, 0)])
        self.assertIsNone(budget.cgroup_limit_gb(d, base))
        self.assertIsNone(budget.cgroup_free_gb(d, base))

    def test_free_and_total_take_the_limit(self):
        with mock.patch.object(budget, "cgroup_free_gb", return_value=0.25), \
                mock.patch.object(budget, "cgroup_limit_gb", return_value=1.5), \
                mock.patch.dict(os.environ, {"BNGE_TOTAL_GB": ""}):
            if sys.platform.startswith("linux"):
                self.assertAlmostEqual(budget.free_gb(), 0.25)
                self.assertAlmostEqual(budget.total_gb(), 1.5)
            with mock.patch.object(budget, "CGROUP_MEM", False):
                self.assertGreater(budget.total_gb() or 99, 1.5, "BNGE_CGROUP_MEM=off: the machine's")

    def test_no_cgroup(self):
        self.assertIsNone(budget.cgroup_free_gb(""))
        self.assertIsNone(budget.cgroup_limit_gb(""))


class PriorityTest(unittest.TestCase):
    """lower_priority in a child process: Windows' classes (below normal for the server; a worker keeps its
    parent's, never idle: starved on the server's few cores), elsewhere niceness."""

    def run_child(self, code):
        import subprocess
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {here!r}); import budget\n" + code],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_lowered(self):
        self.assertIsNone(budget.lower_priority(0))
        if sys.platform == "win32":
            get = ("import ctypes; from ctypes import wintypes; k=ctypes.WinDLL('kernel32'); "
                   "k.GetCurrentProcess.restype=wintypes.HANDLE; k.GetPriorityClass.argtypes=(wintypes.HANDLE,); "
                   "print(budget.lower_priority({n}, {w}), hex(k.GetPriorityClass(k.GetCurrentProcess())))")
            self.assertEqual(self.run_child(get.format(n=10, w=False)), "below normal 0x4000")
            self.assertTrue(self.run_child(get.format(n=3, w=True)).startswith("None "), "a worker: as inherited")
            # (the work for later: idle, its own class a share of the time. Its share's thread not started here: it
            # raises the class again at its own moment of the period, which BackgroundTest checks without a clock race)
            unstarted = ("import types; budget.threading = types.SimpleNamespace("
                         "Thread=lambda **kw: types.SimpleNamespace(start=lambda: None))\n")
            for n in (4, 6, 9):
                self.assertEqual(self.run_child(unstarted + get.format(n=n, w=True)),
                                 "idle, its class 1/8 of the time 0x40")
        elif hasattr(os, "nice"):
            # (+3, or up to the ceiling of 19 when the test itself already runs nice: a niced shell's gate run)
            got = self.run_child("import os; b=os.nice(0); budget.lower_priority(3); print(os.nice(0)-b, b)").split()
            self.assertEqual(int(got[0]), min(3, 19 - int(got[1])))


class BackgroundTest(unittest.TestCase):
    """background: the idle class, and the process's own class for BACKGROUND_SHARE of every period (any system:
    kernel32 stood in for)."""

    class K32:
        def __init__(self, cls):
            self.cls, self.calls, self.thread = cls, [], None

        def GetCurrentProcess(self):
            return -1

        def GetCurrentThread(self):
            return -2

        def GetPriorityClass(self, h):
            return self.cls

        def SetPriorityClass(self, h, cls):
            self.cls = cls
            self.calls.append(("class", cls))
            return 1

        def SetThreadPriority(self, h, p):
            self.thread = p
            return 1

    def test_its_class_for_a_share_of_the_time(self):
        k, slept, runs = self.K32(budget.WIN_BELOW_NORMAL), [], []
        how = budget.background(k, sleep=lambda s: (slept.append(s), k.calls.append(("sleep", s))), rounds=2,
                                start=runs.append)
        self.assertEqual(how, "idle, its class 1/8 of the time")
        self.assertEqual(k.calls, [("class", budget.WIN_IDLE)], "idle at once, before its thread runs")
        runs[0]()
        self.assertEqual(k.thread, budget.WIN_THREAD_TIME_CRITICAL)
        high = budget.BACKGROUND_PERIOD_S * budget.BACKGROUND_SHARE
        self.assertEqual([c for c in k.calls[2:]],      # (after its own moment of the period: slept[0])
                         [("class", budget.WIN_BELOW_NORMAL), ("sleep", high), ("class", budget.WIN_IDLE),
                          ("sleep", budget.BACKGROUND_PERIOD_S - high)] * 2)
        self.assertLess(slept[0], budget.BACKGROUND_PERIOD_S)
        self.assertGreater(slept[0], 0, "idle first: never back in its class before background has returned")
        self.assertEqual(k.cls, budget.WIN_IDLE)

    def test_the_processes_moments_spread_over_the_period(self):
        # (Windows' process ids are multiples of 4: 16 of them in a row, 16 moments)
        moments = set()
        for pid in range(4, 68, 4):
            slept, runs = [], []
            with mock.patch.object(budget, "_DUE_NOW", []), mock.patch.object(budget.os, "getpid", lambda: pid):
                budget.background(self.K32(budget.WIN_BELOW_NORMAL), sleep=slept.append, rounds=0, start=runs.append)
                runs[0]()
            moments.add(slept[0])
        self.assertEqual(len(moments), 16)
        self.assertGreater(min(moments), 0)

    def test_work_the_car_is_about_to_need_keeps_its_class(self):
        k, runs, now = self.K32(budget.WIN_BELOW_NORMAL), [], [1000.0]
        job = budget.due(1003.0)        # (urgent from 1003 on)

        def sleep(s):
            k.calls.append(("sleep", s))
            now[0] += s
        with mock.patch.object(budget.time, "time", lambda: now[0]), mock.patch.object(budget, "_DUE_NOW", []):
            budget.background(k, sleep=sleep, rounds=3, start=runs.append)
            self.assertFalse(budget.pressed())
            with job:
                self.assertFalse(budget.pressed(), "not yet")
                self.assertEqual(k.cls, budget.WIN_IDLE)
                k.calls.clear()
                now[0] = 1000.0
                with mock.patch.object(budget.os, "getpid", lambda: 0):
                    runs[0]()
            classes = [c[1] for c in k.calls if c[0] == "class"]
            # (its share of rounds 1 and 2 ends at 1000.3125 and 1002.3125: idle again; round 3's at 1004.3125: urgent)
            self.assertEqual(classes, [budget.WIN_BELOW_NORMAL, budget.WIN_IDLE, budget.WIN_BELOW_NORMAL,
                                       budget.WIN_IDLE, budget.WIN_BELOW_NORMAL])
            self.assertFalse(budget.pressed(), "done: work for later again")
            k.cls = budget.WIN_IDLE
            with budget.due(now[0] - 1.0):
                self.assertEqual(k.cls, budget.WIN_BELOW_NORMAL, "urgent as it begins: its class at once")
            with budget.due(None):
                self.assertFalse(budget.pressed())

    def test_an_idle_process_stays_as_it_is(self):
        k, runs = self.K32(budget.WIN_IDLE), []
        self.assertIsNone(budget.background(k, start=runs.append))
        self.assertEqual((k.calls, runs), ([], []))

    def test_only_the_work_for_later(self):
        self.assertGreater(budget.BACKGROUND_NICE, 3, "the road tiles' and the trees' workers keep the server's class")


class RushTest(unittest.TestCase):
    """rush: the calling thread one step above the server's others while a job the car needs by now runs."""

    def run_with(self, body):
        levels = []
        with mock.patch.object(budget, "_thread_priority", lambda level: levels.append(level) or True), \
                mock.patch.object(budget.time, "time", lambda: 1000.0), mock.patch.object(budget, "_RUSH", threading.local()):
            body()
        return levels

    def test_from_its_moment_on(self):
        def body():
            with budget.rush(1000.0) as r:
                self.assertTrue(r.on)
        self.assertEqual(self.run_with(body), [budget.WIN_THREAD_ABOVE_NORMAL, budget.WIN_THREAD_NORMAL])

    def test_not_before_and_not_work_for_later(self):
        def body():
            with budget.rush(1000.5) as r:
                self.assertFalse(r.on)
            with budget.rush(None) as r:
                self.assertFalse(r.on)
        self.assertEqual(self.run_with(body), [])

    def test_one_inside_another(self):
        def body():
            with budget.rush(990.0):
                with budget.rush(1001.0):
                    pass
                with budget.rush(995.0):
                    pass
        self.assertEqual(self.run_with(body), [budget.WIN_THREAD_ABOVE_NORMAL, budget.WIN_THREAD_NORMAL],
                         "raised once, lowered when the outer one ends")

    def test_back_to_normal_when_the_job_fails(self):
        def body():
            with self.assertRaises(KeyError):
                with budget.rush(0.0):
                    raise KeyError("x")
        self.assertEqual(self.run_with(body)[-1], budget.WIN_THREAD_NORMAL)

    def test_a_priority_that_cannot_be_set_does_not_stop_the_job(self):
        def no(level):
            raise OSError("no")
        with mock.patch.object(budget, "_thread_priority", no), mock.patch.object(budget, "_RUSH", threading.local()):
            with budget.rush(0.0) as r:
                self.assertTrue(r.on)

    def test_the_threads_own_step(self):
        if sys.platform != "win32":
            self.assertFalse(budget._thread_priority(budget.WIN_THREAD_ABOVE_NORMAL))
            return
        got = []

        def run():          # (a thread of its own: the test runner's keeps its priority)
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32")
            k.GetCurrentThread.restype = wintypes.HANDLE
            k.GetThreadPriority.argtypes = (wintypes.HANDLE,)
            with budget.rush(0.0):
                got.append(k.GetThreadPriority(k.GetCurrentThread()))
            got.append(k.GetThreadPriority(k.GetCurrentThread()))
        t = threading.Thread(target=run)
        t.start()
        t.join()
        self.assertEqual(got, [1, 0])


class RaiseThreadTest(unittest.TestCase):
    """raise_thread: the event loop's thread one step above the process's others on Windows, nothing elsewhere."""

    def test_raised(self):
        if sys.platform != "win32":
            self.assertIsNone(budget.raise_thread())
            return
        import threading
        got = []

        def run():          # (a thread of its own: the test runner's keeps its priority)
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32")
            k.GetCurrentThread.restype = wintypes.HANDLE
            k.GetThreadPriority.argtypes = (wintypes.HANDLE,)
            got.append((budget.raise_thread(), k.GetThreadPriority(k.GetCurrentThread())))
        t = threading.Thread(target=run)
        t.start()
        t.join()
        self.assertEqual(got, [("thread above normal", 1)])


if __name__ == "__main__":
    unittest.main()
