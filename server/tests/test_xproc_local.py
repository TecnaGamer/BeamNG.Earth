"""xproc.local_locks: the cross-process lock files (and the DEM mirror's claims) kept in the temporary folder instead of
beside their work when the cache is on a hard disk of its own. Every process maps a work path to the same lock file;
the work's own folder is still made; the switch, the decision rule and the prune; and the whole lock suite again with
the locks there (LocalLockTest)."""
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import blockcache  # noqa: E402
import dem  # noqa: E402
import plancache  # noqa: E402
import xproc  # noqa: E402
from test_plancache import LockTest  # noqa: E402


class _Local:
    """Local locks on, in a folder of the test's own (never the real temporary one), for the test's length."""

    def local_on(self):
        self.local = tempfile.mkdtemp()
        old = (os.environ.get(xproc.LOCAL_ENV), list(xproc._LOCAL), os.environ.get(xproc.ROOT_ENV))
        os.environ[xproc.LOCAL_ENV] = self.local
        os.environ.pop(xproc.ROOT_ENV, None)
        xproc._LOCAL[:] = [None, False, None]

        def back():
            for name, v in ((xproc.LOCAL_ENV, old[0]), (xproc.ROOT_ENV, old[2])):
                if v is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = v
            xproc._LOCAL[:] = old[1]
            shutil.rmtree(self.local, ignore_errors=True)
        self.addCleanup(back)

    def forget_held(self, *roots):
        with xproc._HELD_LOCK:
            for table in (xproc._HELD, xproc._PENDING):
                for lk in [k for k in table if any(k.startswith(r) for r in roots)]:
                    del table[lk]
        getattr(xproc._MINE, "held", set()).clear()


class WhereTest(_Local, unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self.forget_held, self.dir)

    def test_off_a_lock_is_beside_its_work(self):
        with mock.patch.object(xproc, "_LOCAL", [None, True, None]):
            p = os.path.join(self.dir, "a", "b.npz.lock")
            self.assertEqual(xproc.where(p), p)

    def test_on_the_same_file_for_every_spelling_and_never_mapped_twice(self):
        self.local_on()
        p = os.path.join(self.dir, "mapdata", "c.npz.lock")
        w = xproc.where(p)
        self.assertTrue(os.path.normcase(w).startswith(os.path.normcase(self.local) + os.sep))
        self.assertTrue(os.path.normcase(w).endswith(os.path.normcase("-c.npz.lock")))
        self.assertEqual(xproc.where(os.path.join(self.dir, "mapdata", ".", "c.npz.lock")), w)
        if os.name == "nt":
            self.assertEqual(xproc.where(p.upper()), w)
        self.assertEqual(xproc.where(w), w)
        self.assertNotEqual(xproc.where(os.path.join(self.dir, "mapdata", "d.npz.lock")), w)

    def test_take_and_release_leave_nothing_beside_the_work(self):
        self.local_on()
        work = os.path.join(self.dir, "dem", "locks", "src-14-1-2.lock")
        self.assertTrue(xproc.take(work))
        self.assertFalse(os.path.exists(work))
        self.assertTrue(os.path.exists(xproc.where(work)))
        self.assertTrue(os.path.isdir(os.path.dirname(work)))     # (the work's folder made as before)
        self.assertEqual(xproc._holder(work)[2], os.getpid())
        xproc.release(work)
        self.assertFalse(os.path.exists(xproc.where(work)))
        self.assertTrue(xproc.holds_none())

    def test_once_makes_the_works_folder_and_hands_the_work_here(self):
        self.local_on()
        out = os.path.join(self.dir, "mapdata", "x", "y.npz")
        got, mine = xproc.once(out + ".lock", lambda: out if os.path.exists(out) else None, 5.0)
        self.assertEqual((got, mine), (None, True))
        self.assertTrue(os.path.isdir(os.path.dirname(out)))
        self.assertFalse(os.path.exists(out + ".lock"))
        with open(out, "wb") as fh:
            fh.write(b"x")
        xproc.release(out + ".lock")
        self.assertEqual(xproc.once(out + ".lock", lambda: out if os.path.exists(out) else None, 5.0), (out, False))

    def test_another_process_with_the_same_setting_sees_the_lock(self):
        """The lock taken here by its work path is held for a second process given the same LOCAL_ENV (as earthd's
        workers inherit it), and free for it once released."""
        self.local_on()
        work = os.path.join(self.dir, "plans", "run", "14_1_2.npz.lock")
        self.assertTrue(xproc.take(work))
        code = textwrap.dedent(f"""
            import sys
            sys.path.insert(0, {os.path.join(HERE, '..')!r})
            import xproc
            print("taken" if xproc.take({work!r}) else "held", flush=True)
        """)
        env = dict(os.environ)
        env[xproc.LOCAL_ENV] = self.local

        def other():
            r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
            return r.stdout.strip() or r.stderr
        self.assertEqual(other(), "held")
        xproc.release(work)
        self.assertEqual(other(), "taken")

    def test_a_plan_cells_busy_look_finds_a_local_lock(self):
        self.local_on()
        os.environ[plancache.RUN_ENV] = "test"
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)
        store = plancache.PlanCache(self.dir, "s")
        key = (14, 1, 2)
        lock = store._path(key) + ".lock"
        self.assertFalse(store.busy(key))
        self.assertTrue(xproc.take(lock))
        self.assertTrue(store.busy(key))
        self.assertFalse(os.path.exists(lock))
        xproc.release(lock)
        self.assertFalse(store.busy(key))

    def test_the_dem_mirrors_claims_follow_the_locks(self):
        self.local_on()
        tile = os.path.join(self.dir, "decoded", "v4", "g1", "15", "5213", "9727.f32z")
        fake = SimpleNamespace(_mirror_path=lambda key: tile)
        self.assertTrue(dem.Dem._mirror_claim(fake, (15, 5213, 9727)))
        self.assertFalse(os.path.exists(tile + ".claim"))
        self.assertTrue(os.path.exists(xproc.where(tile + ".claim")))
        self.assertIsNone(dem.Dem._mirror_claim(fake, (15, 5213, 9727)))     # (another process's claim: wait)
        os.remove(xproc.where(tile + ".claim"))
        self.assertTrue(dem.Dem._mirror_claim(fake, (15, 5213, 9727)))

    def test_only_the_caches_locks_move(self):
        """A lock outside the cache the decision was made for (the game's materials file, shared with servers of
        other caches) stays beside its work: every server takes the same file whatever its setting."""
        self.local_on()
        cache = os.path.join(self.dir, "cache")
        os.environ[xproc.ROOT_ENV] = cache + os.sep         # (a trailing separator as well)
        xproc._LOCAL[:] = [None, False, None]
        inside = os.path.join(cache, "dem", "locks", "a.lock")
        outside = os.path.join(self.dir, "game", "art", "main.materials.json.lock")
        self.assertNotEqual(xproc.where(inside), inside)
        self.assertEqual(xproc.where(outside), outside)
        self.assertEqual(xproc.where(os.path.join(self.dir, "cache-2", "a.lock")),
                         os.path.join(self.dir, "cache-2", "a.lock"))       # (a sibling sharing the prefix)
        self.assertTrue(xproc.take(outside))
        self.assertTrue(os.path.exists(outside))
        xproc.release(outside)

    def test_a_folder_ending_in_a_separator_maps_once(self):
        self.local_on()
        os.environ[xproc.LOCAL_ENV] = self.local + os.sep
        xproc._LOCAL[:] = [None, False, None]
        w = xproc.where(os.path.join(self.dir, "x.npz.lock"))
        self.assertEqual(xproc.where(w), w)

    def test_a_holders_token_is_read_by_the_work_path(self):
        self.local_on()
        work = os.path.join(self.dir, "mapdata", "t.npz.lock")
        self.assertTrue(xproc.take(work))
        self.assertIsNotNone(xproc._token(work))
        self.assertEqual(xproc._token(work), xproc._token(xproc.where(work)))
        xproc.release(work)

    def test_roadz_breaks_a_dead_holders_claim_at_once(self):
        """roadz._await_part reads the holder by the work path: a claim whose process is gone is taken over at once
        (not after its wait) with the locks local as beside the work."""
        import roadz
        self.local_on()
        lock = os.path.join(self.dir, "lidar", "n1.lock")
        part = os.path.join(self.dir, "lidar", "n1.part")
        real = xproc.where(lock)
        os.makedirs(os.path.dirname(real), exist_ok=True)
        dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                              text=True).stdout.strip()
        with open(real, "w") as fh:          # (another process's lock, as take writes it, its process ended)
            fh.write(f"1 0 {dead} tok-dead")
        t0 = time.monotonic()
        got = roadz._await_part(lock, part, 4.0)
        self.assertEqual(got, (None, True))
        self.assertLess(time.monotonic() - t0, 2.0)
        xproc.release(lock)

    def test_the_settings_change_no_block_key(self):
        with mock.patch.dict(os.environ, {xproc.LOCAL_ENV: self.dir, xproc.SWITCH_ENV: "on", xproc.ROOT_ENV: self.dir}):
            keyed = dict(blockcache.env_key())
        self.assertNotIn(xproc.LOCAL_ENV, keyed)
        self.assertNotIn(xproc.SWITCH_ENV, keyed)
        self.assertNotIn(xproc.ROOT_ENV, keyed)
        with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": xproc.SWITCH_ENV + "=off"}):
            self.assertNotIn("BNGE_SERVER_ENV", dict(blockcache.env_key()),
                             "the switch through the launcher's server variable keys nothing either")

    def test_the_job_trace_records_the_works_lock(self):
        import jobtrace
        self.local_on()
        out = os.path.join(self.dir, "plans", "run", "r10", "sig", "14_1_2.npz")
        seen = []
        with mock.patch.object(jobtrace, "ON", True), \
                mock.patch.object(jobtrace, "wait", lambda kind, secs, **f: seen.append((kind, f))):
            self.assertEqual(xproc.once(out + ".lock", lambda: None, 5.0), (None, True))
        self.assertFalse(os.path.exists(out + ".lock"), "the lock itself is still the local one")
        xproc.release(out + ".lock")
        self.assertEqual(len(seen), 1)
        kind, f = seen[0]
        self.assertEqual((kind, f["lock"], f["cls"], f["outcome"]), ("w_plans", "14_1_2.npz.lock", "plan", "mine"))


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.old = (os.environ.get(xproc.LOCAL_ENV), list(xproc._LOCAL), os.environ.get(xproc.ROOT_ENV))
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def tearDown(self):
        for name, v in ((xproc.LOCAL_ENV, self.old[0]), (xproc.ROOT_ENV, self.old[2])):
            if v is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = v
        xproc._LOCAL[:] = self.old[1]

    def test_off_says_so_to_the_workers(self):
        self.assertIsNone(xproc.local_locks(self.tmp, "off"))
        self.assertEqual(os.environ[xproc.LOCAL_ENV], "")
        self.assertEqual(xproc.where(os.path.join(self.tmp, "a.lock")), os.path.join(self.tmp, "a.lock"))

    def test_on_uses_the_temporary_folder(self):
        with mock.patch("tempfile.gettempdir", return_value=self.tmp):
            d = xproc.local_locks(os.path.join(self.tmp, "cache"), "on")
        self.assertTrue(d.startswith(self.tmp))
        self.assertTrue(os.path.isdir(d))
        self.assertEqual(os.environ[xproc.LOCAL_ENV], d)
        self.assertEqual(os.path.normcase(os.environ[xproc.ROOT_ENV]),
                         os.path.normcase(os.path.join(self.tmp, "cache")))

    def test_auto_leaves_a_cache_on_the_temporary_folders_drive(self):
        self.assertIsNone(xproc.local_locks(os.path.join(tempfile.gettempdir(), "earth-cache"), "auto"))

    def test_auto_rule(self):
        if os.name != "nt":
            self.assertFalse(xproc._apart_and_slow("/mnt/usb/cache"))
            return
        self.assertFalse(xproc._apart_and_slow(r"\\nas\share\cache"))       # (a share: maybe other PCs' locks too)
        temp_drive = os.path.splitdrive(tempfile.gettempdir())[0]
        other = "Q:" if temp_drive.upper() != "Q:" else "R:"
        import ctypes
        with mock.patch.object(ctypes.windll.kernel32, "GetDriveTypeW", return_value=3), \
                mock.patch.object(xproc, "seek_penalty", return_value=True):
            self.assertTrue(xproc._apart_and_slow(other + r"\BeamNG.Earth\cache"))       # a hard disk
        with mock.patch.object(ctypes.windll.kernel32, "GetDriveTypeW", return_value=3), \
                mock.patch.object(xproc, "seek_penalty", return_value=None):
            self.assertTrue(xproc._apart_and_slow(other + r"\cache"))       # a USB bridge that does not say
        with mock.patch.object(ctypes.windll.kernel32, "GetDriveTypeW", return_value=3), \
                mock.patch.object(xproc, "seek_penalty", return_value=False):
            self.assertFalse(xproc._apart_and_slow(other + r"\cache"))      # an SSD
        with mock.patch.object(ctypes.windll.kernel32, "GetDriveTypeW", return_value=4):
            self.assertFalse(xproc._apart_and_slow(other + r"\cache"))      # a mapped network drive
        self.assertFalse(xproc._apart_and_slow(os.path.join(tempfile.gettempdir(), "cache")))
        with mock.patch.object(xproc, "_real", side_effect=lambda p: r"\\nas\share\cache" if "cache" in p else
                               tempfile.gettempdir()), \
                mock.patch.object(ctypes.windll.kernel32, "GetDriveTypeW", return_value=3), \
                mock.patch.object(xproc, "seek_penalty", return_value=True):
            self.assertFalse(xproc._apart_and_slow(other + r"\cache"))     # a local link to a share is the share
        nowhere = os.path.join(tempfile.gettempdir(), "bnge-no-such-folder", "cache")
        self.assertEqual(os.path.normcase(xproc._real(nowhere)), os.path.normcase(os.path.realpath(nowhere)))

    def test_seek_penalty_never_raises(self):
        self.assertIn(xproc.seek_penalty(tempfile.gettempdir()), (True, False, None))
        self.assertIsNone(xproc.seek_penalty(r"\\nas\share\cache"))

    def test_prune_takes_only_old_files(self):
        os.environ[xproc.LOCAL_ENV] = self.tmp
        xproc._LOCAL[:] = [None, False, None]
        os.makedirs(os.path.join(self.tmp, "ab"))
        old, new = os.path.join(self.tmp, "ab", "1-x.lock"), os.path.join(self.tmp, "ab", "2-y.lock")
        for p in (old, new):
            open(p, "wb").close()
        t = time.time() - xproc.LOCAL_KEEP_S - 60
        os.utime(old, (t, t))
        self.assertEqual(xproc.prune_local(), 1)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))


class LocalLockTest(_Local, LockTest):
    """The whole lock suite (test_plancache.LockTest) with the locks in the local folder, taken by their path there."""

    def setUp(self):
        self.local_on()
        super().setUp()
        self.lock = xproc.where(os.path.join(self.dir, "x.lock"))
        os.makedirs(os.path.dirname(self.lock), exist_ok=True)     # (its tests write the lock file themselves, as another holder)

    def tearDown(self):
        self.forget_held(self.dir, self.local)
        super().tearDown()

    def test_put_off_releases_never_starve_the_held_locks(self):
        self.skipTest("reads xproc's own tables (_PENDING, _guard_path) by the work paths it takes; with local locks they are keyed "
                      "by the local file. The heartbeat's batching is the same code either way (test_plancache runs it)")


del LockTest            # (run once, in test_plancache)


if __name__ == "__main__":
    unittest.main()
