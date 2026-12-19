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
import symlinks  # noqa: E402  (#427: whether this machine lets a test make a link)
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
        # (the drive not shared: whether this PC shares its temporary folder's drive is the PC's, test_a_shared_drive_*)
        with mock.patch("tempfile.gettempdir", return_value=self.tmp), \
                mock.patch.object(xproc, "_shared", return_value=False):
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
        old, new = (os.path.join(self.tmp, "ab", "0123456789abcdef-x.lock"),
                    os.path.join(self.tmp, "ab", "fedcba9876543210-y.lock"))
        for p in (old, new):
            open(p, "wb").close()
        t = time.time() - xproc.LOCAL_KEEP_S - 60
        os.utime(old, (t, t))
        self.assertEqual(xproc.prune_local(), 1)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))


class _Servers:
    """A cache and two temporary folders; xproc's decision state put back after the test (this process plays one
    server, a child process the other)."""

    def servers_setup(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(self.cache)
        self.temp_a, self.temp_b = os.path.join(self.tmp, "ta"), os.path.join(self.tmp, "tb")
        os.makedirs(self.temp_a)
        os.makedirs(self.temp_b)
        old = (os.environ.get(xproc.LOCAL_ENV), list(xproc._LOCAL), os.environ.get(xproc.ROOT_ENV))

        def back():
            getattr(xproc, "forget_server", lambda: None)()
            for name, v in ((xproc.LOCAL_ENV, old[0]), (xproc.ROOT_ENV, old[2])):
                if v is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = v
            xproc._LOCAL[:] = old[1]
            with xproc._HELD_LOCK:
                for table in (xproc._HELD, xproc._PENDING):
                    for lk in [k for k in table if k.startswith(self.tmp)]:
                        del table[lk]
            getattr(xproc._MINE, "held", set()).clear()
        self.addCleanup(back)

    def server(self, cache, mode, temp, work, host=None):
        """Another server (a child process): local_locks(cache, mode) with temp as its temporary folder, then
        take(work); runs until its stdin closes. -> (its local folder or "None", "taken"/"held")."""
        code = textwrap.dedent(f"""
            import socket, sys
            sys.path.insert(0, {os.path.join(HERE, '..')!r})
            if {host!r} is not None:
                socket.gethostname = lambda: {host!r}
            import xproc
            d = xproc.local_locks({cache!r}, {mode!r})
            print(d, "taken" if xproc.take({work!r}) else "held", flush=True)
            sys.stdin.read()
        """)
        env = {k: v for k, v in os.environ.items() if k not in (xproc.LOCAL_ENV, xproc.ROOT_ENV, xproc.SWITCH_ENV)}
        env.update(TMPDIR=temp, TEMP=temp, TMP=temp)
        p = subprocess.Popen([sys.executable, "-c", code], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)

        def end():
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            p.stdout.close()
            p.stderr.close()
        self.addCleanup(end)
        self.last_end = end
        line = p.stdout.readline().split()
        if len(line) != 2:
            end()
            self.fail("the other server said nothing: " + p.stderr.read()[-2000:])
        return line[0], line[1]

    def here(self, cache, mode, temp):
        with mock.patch("tempfile.gettempdir", return_value=temp):
            return xproc.local_locks(cache, mode)


@unittest.skipIf(os.name == "nt", "the other server's temporary folder is set by TMPDIR (Linux)")
class SharedCacheTest(_Servers, unittest.TestCase):
    """Codex 1672 r1 P2 #1: servers sharing a cache see each other's claims, whatever their temporary folders,
    their switches or their spelling of the cache (a link to it)."""

    def setUp(self):
        self.servers_setup()
        self.work = os.path.join(self.cache, "dem", "locks", "14-1-2.lock")

    def test_on_here_with_another_temporary_folder(self):
        d, got = self.server(self.cache, "on", self.temp_a, self.work)
        self.assertEqual(got, "taken")
        self.assertNotEqual(d, "None")
        self.here(self.cache, "on", self.temp_b)
        self.assertFalse(xproc.take(self.work), "the other server's claim is not seen: two servers do the work")

    def test_off_here_while_the_other_moved_its_locks(self):
        d, got = self.server(self.cache, "on", self.temp_a, self.work)
        self.assertEqual(got, "taken")
        self.here(self.cache, "off", self.temp_b)
        self.assertFalse(xproc.take(self.work))

    def test_on_here_while_the_other_keeps_them_in_the_cache(self):
        d, got = self.server(self.cache, "off", self.temp_a, self.work)
        self.assertEqual((d, got), ("None", "taken"))
        self.here(self.cache, "on", self.temp_b)
        self.assertFalse(xproc.take(self.work))

    def test_a_link_to_the_cache_is_the_same_cache(self):
        alias = os.path.join(self.tmp, "alias")
        os.symlink(self.cache, alias)
        d, got = self.server(alias, "on", self.temp_a, os.path.join(alias, "dem", "locks", "14-1-2.lock"))
        self.assertEqual(got, "taken")
        self.here(self.cache, "on", self.temp_a)
        self.assertFalse(xproc.take(self.work), "a link's spelling hashed to another lock file")

    def test_a_server_of_another_pc_that_moved_its_locks_stops_this_one(self):
        """Codex 1672 r2 P2 #5: a cache shared over the network (its drive not seen as shared: an admin share, say);
        the other PC's server moved its locks to its own temporary folder, where this server cannot see them. Kept
        beside the work here, both took the same claim; now this server does not start (no split), whatever its
        switch."""
        d, got = self.server(self.cache, "on", self.temp_a, self.work, host="other-pc")
        self.assertNotEqual(d, "None")
        for mode in ("on", "off"):
            with self.subTest(mode=mode), self.assertRaises(xproc.Refused):
                self.here(self.cache, mode, self.temp_b)
            self.assertEqual(os.environ.get(xproc.LOCAL_ENV) or "", "")

    def test_a_cache_used_from_another_pc_lately_is_not_moved(self):
        d, got = self.server(self.cache, "off", self.temp_a, self.work, host="other-pc")
        self.assertEqual(d, "None")
        self.assertIsNone(self.here(self.cache, "on", self.temp_b))

    def test_a_cache_another_pcs_server_used_and_left_is_not_moved(self):
        """That server ended (its entry kept, marked ended): its PC may come back while this one runs."""
        d, got = self.server(self.cache, "on", self.temp_a, self.work, host="other-pc")
        self.assertNotEqual(d, "None")
        self.last_end()
        self.assertIsNone(self.here(self.cache, "on", self.temp_b))

    def test_a_server_of_this_pc_that_ended_decides_nothing(self):
        d, got = self.server(self.cache, "off", self.temp_a, self.work)
        self.last_end()
        self.assertIsNotNone(self.here(self.cache, "on", self.temp_b))
        reg = os.path.join(self.cache, xproc.SERVERS_DIR)
        self.assertEqual([n for n in os.listdir(reg) if n.endswith(".json")],
                         [os.path.basename(xproc._SERVER[0])], "the ended server's entry removed, this one's written")


@unittest.skipIf(os.name == "nt", "the other server's temporary folder is set by TMPDIR (Linux)")
class RegistryRound2Test(_Servers, unittest.TestCase):
    """Codex 1672 r2 P2 #2, #3: a running server is seen by every later one (its liveness an OS lock, not a heartbeat's
    freshness), and a server that cannot read or write the cache's registry does not guess where the locks are."""

    def setUp(self):
        self.servers_setup()
        self.work = os.path.join(self.cache, "dem", "locks", "14-1-2.lock")
        self.reg = os.path.join(self.cache, xproc.SERVERS_DIR)

    def entries(self):
        return sorted(n for n in os.listdir(self.reg) if n.endswith(".json"))

    def test_a_missed_heartbeat_never_hides_a_running_server(self):
        """#2: A moved its locks; its entry not refreshed for 121 s (a suspend, a stalled disk); A takes a fresh lock.
        B (off) followed nothing, removed A's entry and took the same work."""
        d, got = self.server(self.cache, "on", self.temp_a, self.work)
        self.assertEqual(got, "taken")
        self.assertNotEqual(d, "None")
        t = time.time() - xproc.STALE_S - 1
        for n in os.listdir(self.reg):
            os.utime(os.path.join(self.reg, n), (t, t))
        mine = self.here(self.cache, "off", self.temp_b)
        self.assertEqual(mine, d, "B did not follow the running server")
        self.assertFalse(xproc.take(self.work), "both servers took the same work")
        self.assertEqual(len(self.entries()), 2, "A's entry removed while A runs")

    def test_a_dead_servers_entry_with_its_pid_reused_is_dropped(self):
        """A same-PC entry whose process is gone, its pid now another live process's (this test's parent): not live
        (nobody holds its lock), removed; this server decides alone."""
        os.makedirs(self.reg)
        ghost = os.path.join(self.reg, f"{xproc._host()}-{os.getppid()}.json")
        with open(ghost, "w") as fh:
            fh.write('{"host": "%s", "pid": %d, "dir": "%s"}' % (xproc._host(), os.getppid(), self.temp_a))
        self.assertIsNone(self.here(self.cache, "off", self.temp_b))
        self.assertFalse(os.path.exists(ghost))

    def test_a_guard_let_go_within_the_wait_is_waited_for(self):
        os.makedirs(self.reg)
        fd = os.open(os.path.join(self.reg, "decide.guard"), os.O_RDWR | os.O_CREAT, 0o644)
        self.assertTrue(xproc._try_lock(fd))
        import threading
        threading.Timer(0.5, xproc._unlock, (fd,)).start()
        with mock.patch.object(xproc, "DECIDE_WAIT_S", 0.1), mock.patch.object(xproc, "DECIDE_GIVEUP_S", 30.0, create=True):
            self.assertIsNone(self.here(self.cache, "off", self.temp_b))
        self.assertEqual(len(self.entries()), 1)


class _Registry(_Servers):
    """Hand-made entries in the cache's server list; a running server's .live lock held by this process."""

    def base(self):
        return os.path.join(self.reg, xproc.re.sub(r"[^A-Za-z0-9_.-]", "_", xproc._host()) + f"-{os.getpid()}")

    def hold_live(self, path):
        """A running server's .live file: its OS lock held (by this process, through another open file)."""
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        self.assertTrue(xproc._try_lock(fd))
        self.addCleanup(xproc._unlock, fd)

    def entry(self, name, text, live=True):
        os.makedirs(self.reg, exist_ok=True)
        with open(os.path.join(self.reg, name + ".json"), "w") as fh:
            fh.write(text)
        if live:
            self.hold_live(os.path.join(self.reg, name + ".live"))


@unittest.skipIf(os.name == "nt", "flock: a second open of a file in this process is refused its lock (Linux); "
                                  "msvcrt's byte locks on Windows not tried here")
class FallBackLoudlyTest(_Registry, unittest.TestCase):
    """Round 3 (the user, 2026-12-15): a server that cannot tell where the cache's other servers keep their lock files
    (the registry not made or listed, its guard not had, a running server's entry unreadable, its own entry not
    written or locked, running servers in two places) starts anyway: one warning saying why, its locks beside their
    work in the cache, as before local locks (dev), whatever its switch. It refuses to start only when it positively
    sees a running server (its .live lock held) whose readable entry says it moved its locks where this one cannot
    use them (FallBackRefusalTest)."""

    def setUp(self):
        self.servers_setup()
        self.work = os.path.join(self.cache, "dem", "locks", "14-1-2.lock")
        self.reg = os.path.join(self.cache, xproc.SERVERS_DIR)
        p = mock.patch.object(xproc, "_shared", return_value=False)     # (on would move them: the faults below don't)
        p.start()
        self.addCleanup(p.stop)

    def falls_back(self, why, mode="on"):
        """here(mode) starts (no exception), one warning naming why, the locks beside their work."""
        with self.assertLogs("earthd.xproc", "WARNING") as logs:
            d = self.here(self.cache, mode, self.temp_b)
        self.assertIsNone(d, "the locks were moved")
        warnings = [r.getMessage() for r in logs.records if r.levelname == "WARNING"]
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn(why, warnings[0])
        self.assertIn("beside their work", warnings[0])
        self.assertEqual(os.environ.get(xproc.LOCAL_ENV) or "", "")
        self.assertEqual(xproc.where(self.work), self.work)
        self.assertTrue(xproc.take(self.work))
        self.assertTrue(os.path.exists(self.work), "the lock made beside its work")
        xproc.release(self.work)
        return warnings[0]

    def test_on_moves_them_with_nothing_wrong(self):
        """(The control: without the faults below, on moves the locks here.)"""
        self.assertIsNotNone(self.here(self.cache, "on", self.temp_b))

    def test_a_registry_that_cannot_be_listed(self):
        real = os.listdir

        def listdir(p="."):
            if os.path.normpath(os.fspath(p)) == os.path.normpath(self.reg):
                raise PermissionError(13, "denied", p)
            return real(p)
        with mock.patch("os.listdir", listdir):
            self.falls_back("cannot be read")

    def test_a_registry_that_cannot_be_made(self):
        open(self.reg, "w").close()
        self.falls_back("cannot be made")

    def test_the_decision_guard_held_too_long(self):
        """A holds the cache's decision guard and stalls: B waits DECIDE_GIVEUP_S, then starts with its locks in the
        cache (no entry written: it never had the guard)."""
        os.makedirs(self.reg)
        self.hold_live(os.path.join(self.reg, "decide.guard"))
        with mock.patch.object(xproc, "DECIDE_WAIT_S", 0.1), mock.patch.object(xproc, "DECIDE_GIVEUP_S", 0.4):
            self.falls_back("deciding")
        self.assertEqual([n for n in os.listdir(self.reg) if n.endswith(".json")], [])

    def test_a_running_servers_entry_that_cannot_be_read(self):
        self.entry("other-pc-999", "{not json")
        for mode in ("on", "off"):
            with self.subTest(mode=mode):
                self.falls_back("cannot be read", mode)

    def test_a_running_servers_entry_without_a_folder(self):
        self.entry("other-pc-999", '{"host": "other-pc", "pid": 999}')
        self.falls_back("cannot be read")

    def test_an_entry_that_cannot_be_written(self):
        """The entry not written (os.replace failed): unseen by the next server, this one moves nothing."""
        with mock.patch.object(xproc, "_write_entry", return_value=False):
            self.falls_back("cannot be written")
        self.assertEqual([n for n in os.listdir(self.reg) if n.endswith(".json")], [])

    def test_an_entry_whose_live_file_cannot_be_locked(self):
        os.makedirs(self.reg)
        self.hold_live(self.base() + ".live")
        self.falls_back("cannot be locked")
        self.assertFalse(os.path.exists(self.base() + ".json"))

    def test_an_entry_whose_live_file_cannot_be_made(self):
        os.makedirs(self.base() + ".live")         # (a folder where the file goes)
        self.falls_back("cannot be made")

    def test_running_servers_in_two_places(self):
        """Two servers of this PC, one with its locks in the cache, one in a folder this one could use: whichever
        this one follows it splits from the other; dev's place, said."""
        user = os.getuid() if hasattr(os, "getuid") else 0
        theirs = os.path.join(self.temp_a, f"bnge-xproc-{user}", "locks")
        os.makedirs(theirs)
        me = xproc._host()
        self.entry(f"{me}-1", '{"host": "%s", "pid": 1, "dir": ""}' % me)
        self.entry(f"{me}-2", '{"host": "%s", "pid": 2, "dir": "%s"}' % (me, theirs))
        self.falls_back("different places")

    def own_entry_dir(self):
        with open(self.base() + ".json", encoding="utf-8") as fh:
            return xproc.json.load(fh)["dir"]

    def test_a_lock_error_on_a_stopped_servers_live_file(self):
        """Codex 1672 r3 P2 #1: another PC's server moved its locks and stopped (its .live not held); the lock try on
        its .live fails with ENOLCK or EIO (not contention). Whether it runs cannot be told: one warning, the locks in
        the cache, no refusal."""
        import errno
        import fcntl
        self.entry("other-pc-998", '{"host": "other-pc", "pid": 998, "dir": "/tmp/bnge-xproc-1000/locks"}', live=False)
        open(os.path.join(self.reg, "other-pc-998.live"), "w").close()
        real = fcntl.flock
        for code in (errno.ENOLCK, errno.EIO):
            def flock(fd, op, code=code):
                if os.readlink(f"/proc/self/fd/{fd}").endswith("other-pc-998.live") and op & fcntl.LOCK_EX:
                    raise OSError(code, os.strerror(code))
                return real(fd, op)
            for mode in ("on", "off"):
                with self.subTest(code=errno.errorcode[code], mode=mode), mock.patch("fcntl.flock", flock):
                    self.falls_back("may be running", mode)

    def test_the_decision_guard_failing_to_lock_is_not_waited_for(self):
        """(The same distinction for the cache's decision guard: ENOLCK is not another server deciding.)"""
        import errno
        import fcntl
        real = fcntl.flock

        def flock(fd, op):
            if os.readlink(f"/proc/self/fd/{fd}").endswith("decide.guard") and op & fcntl.LOCK_EX:
                raise OSError(errno.ENOLCK, "no locks")
            return real(fd, op)
        with mock.patch("fcntl.flock", flock), mock.patch.object(xproc, "DECIDE_WAIT_S", 0.1), \
                mock.patch.object(xproc, "DECIDE_GIVEUP_S", 0.4):
            self.falls_back("cannot be locked")

    def test_a_running_servers_live_file_without_its_entry(self):
        """Codex 1672 r3 P2 #2: a .live held, its .json missing: where that server keeps its locks cannot be told. One
        warning, the locks in the cache, this server's entry published with dir ""."""
        os.makedirs(self.reg)
        self.hold_live(os.path.join(self.reg, "other-pc-999.live"))
        for mode in ("on", "off"):
            with self.subTest(mode=mode):
                self.falls_back("cannot be found", mode)
                self.assertEqual(self.own_entry_dir(), "")

    def test_a_stopped_servers_live_file_without_its_entry_is_nothing(self):
        """(The control: the same .live not held is a leftover; on moves the locks.)"""
        os.makedirs(self.reg)
        open(os.path.join(self.reg, "other-pc-999.live"), "w").close()
        self.assertIsNotNone(self.here(self.cache, "on", self.temp_b))

    def test_a_running_servers_entry_gone_between_listing_and_reading(self):
        """Codex 1672 r3 P2 #2: the .json listed, gone when looked at, its .live held (liveness already told): doubt,
        not a server to forget. B (off) said so once and published dir ""."""
        user = os.getuid() if hasattr(os, "getuid") else 0
        theirs = os.path.join(self.temp_a, f"bnge-xproc-{user}", "locks")
        os.makedirs(theirs)
        me = xproc._host()
        self.entry(f"{me}-2", '{"host": "%s", "pid": 2, "dir": "%s"}' % (me, theirs))
        p = os.path.join(self.reg, f"{me}-2.json")
        real_stat, once = os.stat, []

        def gone(path, *a, **k):
            if not once and isinstance(path, (str, bytes, os.PathLike)) and os.fspath(path) == p:
                once.append(1)
                os.remove(p)
            return real_stat(path, *a, **k)
        with mock.patch("os.stat", gone):
            self.falls_back("cannot be found", "off")
        self.assertEqual(self.own_entry_dir(), "")

    def test_a_running_servers_folder_with_a_null(self):
        """Codex 1672 r3 P3: a same-PC running entry naming a folder with an embedded NUL (valid JSON): that entry is
        doubt, said once; nothing raised."""
        me = xproc._host()
        bad = os.path.join(self.tmp, "bnge-xproc-\u0000", "locks")
        self.entry(f"{me}-2", xproc.json.dumps({"host": me, "pid": 2, "dir": bad}))
        self.falls_back("cannot be used")

    def test_one_warning_for_an_unwritable_folder_and_an_unread_registry(self):
        """Codex 1672 r3 P3: the local folder cannot be written in and the registry cannot be listed: one warning
        naming both."""
        os.makedirs(self.reg)
        real = os.listdir

        def listdir(p="."):
            if os.path.normpath(os.fspath(p)) == os.path.normpath(self.reg):
                raise PermissionError(13, "denied", p)
            return real(p)
        real_probe = xproc._probe

        def probe(folder):
            if folder.startswith(self.temp_b):
                raise PermissionError(13, "denied", folder)
            return real_probe(folder)
        with mock.patch("os.listdir", listdir), mock.patch.object(xproc, "_probe", probe):
            w = self.falls_back("cannot be read")
        self.assertIn("cannot be written in", w)


@unittest.skipIf(os.name == "nt", "flock: a second open of a file in this process is refused its lock (Linux)")
class FallBackRefusalTest(_Registry, unittest.TestCase):
    """Round 3: the one refusal left. Another PC's server positively running on this cache (its .live lock held), its
    entry readable and saying its locks are in its own temporary folder: this server cannot see them, so it does not
    start (xproc.Refused), whatever its switch and whatever else in the registry is in doubt."""

    def setUp(self):
        self.servers_setup()
        self.reg = os.path.join(self.cache, xproc.SERVERS_DIR)

    def test_another_pcs_running_server_with_moved_locks(self):
        self.entry("other-pc-997", "{not json")        # (a doubt as well: refusal wins)
        self.entry("other-pc-998",
                   '{"host": "other-pc", "pid": 998, "dir": "/tmp/bnge-xproc-1000/locks"}')
        for mode in ("on", "off", "auto"):
            with self.subTest(mode=mode), self.assertRaises(xproc.Refused) as cm:
                self.here(self.cache, mode, self.temp_b)
            self.assertIn("other-pc", str(cm.exception))
            self.assertEqual(os.environ.get(xproc.LOCAL_ENV) or "", "")

    def test_a_null_in_another_entrys_folder_does_not_hide_the_refusal(self):
        """Codex 1672 r3 P3: a same-PC running entry whose folder holds an embedded NUL (raised ValueError, earthd then
        started without an entry) beside another PC's running server with moved locks: the refusal wins."""
        me = xproc._host()
        bad = os.path.join(self.tmp, "bnge-xproc-\u0000", "locks")
        self.entry(f"{me}-2", xproc.json.dumps({"host": me, "pid": 2, "dir": bad}))
        self.entry("other-pc-998", '{"host": "other-pc", "pid": 998, "dir": "/tmp/bnge-xproc-1000/locks"}')
        with self.assertRaises(xproc.Refused):
            self.here(self.cache, "off", self.temp_b)

    def test_contention_on_a_live_file_is_running(self):
        """(Codex 1672 r3 P2 #1, the other side: EWOULDBLOCK on the .live is a held lock, so the refusal stands.)"""
        import errno
        import fcntl
        self.entry("other-pc-998", '{"host": "other-pc", "pid": 998, "dir": "/tmp/bnge-xproc-1000/locks"}', live=False)
        open(os.path.join(self.reg, "other-pc-998.live"), "w").close()
        real = fcntl.flock

        def flock(fd, op):
            if os.readlink(f"/proc/self/fd/{fd}").endswith("other-pc-998.live") and op & fcntl.LOCK_EX:
                raise BlockingIOError(errno.EWOULDBLOCK, "busy")
            return real(fd, op)
        with mock.patch("fcntl.flock", flock), self.assertRaises(xproc.Refused):
            self.here(self.cache, "off", self.temp_b)

    def test_the_same_entry_not_running_refuses_nothing(self):
        """(Its .live lock not held: that server ended; another PC used the cache lately, so nothing moves.)"""
        self.entry("other-pc-998",
                   '{"host": "other-pc", "pid": 998, "dir": "/tmp/bnge-xproc-1000/locks"}', live=False)
        self.assertIsNone(self.here(self.cache, "on", self.temp_b))


class LiveProbeTest(unittest.TestCase):
    """Codex 1672 r3 P2 #1: only contention on a .live file's lock says its server runs (flock: EWOULDBLOCK/EAGAIN,
    EACCES; msvcrt.locking LK_NBLCK: EACCES, the CRT's lock violation); any other failure of the lock call cannot
    tell (None). The Windows branch with a stand-in msvcrt (not run on Windows here)."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.remove, self.path)

    def live_with(self, err, platform):
        if platform == "win32":
            def locking(fd, mode, n):
                if mode == fake.LK_NBLCK and err is not None:
                    raise OSError(err, os.strerror(err))
            fake = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
            with mock.patch.object(xproc.sys, "platform", "win32"), mock.patch.dict(sys.modules, {"msvcrt": fake}):
                return xproc._live(self.path)
        import fcntl
        real = fcntl.flock

        def flock(fd, op):
            if op & fcntl.LOCK_EX and err is not None:
                raise OSError(err, os.strerror(err))
            return real(fd, op)
        with mock.patch("fcntl.flock", flock):
            return xproc._live(self.path)

    @unittest.skipIf(os.name == "nt", "fcntl")
    def test_flock(self):
        import errno
        for err, want in ((None, False), (errno.EWOULDBLOCK, True), (errno.EAGAIN, True), (errno.EACCES, True),
                          (errno.ENOLCK, None), (errno.EIO, None), (errno.EBADF, None), (errno.EINVAL, None)):
            with self.subTest(err=err and errno.errorcode[err]):
                self.assertIs(self.live_with(err, "linux"), want)

    def test_msvcrt(self):
        import errno
        for err, want in ((None, False), (errno.EACCES, True), (errno.EIO, None), (errno.EBADF, None),
                          (errno.EINVAL, None), (errno.ENOLCK, None)):
            with self.subTest(err=err and errno.errorcode[err]):
                self.assertIs(self.live_with(err, "win32"), want)


class SharedDriveTest(_Servers, unittest.TestCase):
    """Codex 1672 r2 P2 #5: a cache whose drive is shared with other PCs moves no locks (on as well as auto): a PC
    that comes later could not see them. Windows: a share on the cache's drive in LanmanServer's list (or a list
    that cannot be read); elsewhere a cache on a network file system."""

    def setUp(self):
        self.servers_setup()

    def test_a_shared_drive_moves_nothing(self):
        with mock.patch.object(xproc, "_shared", return_value=True):
            self.assertIsNone(self.here(self.cache, "on", self.temp_b))

    def test_a_drive_not_shared_moves_with_on(self):
        with mock.patch.object(xproc, "_shared", return_value=False):
            self.assertIsNotNone(self.here(self.cache, "on", self.temp_b))

    def test_windows_shares_on_the_caches_drive(self):
        shares = {"Games": ["CSCFlags=0", "MaxUses=4294967295", r"Path=E:\Games", "Permissions=0", "Type=0"],
                  "Music": [r"Path=D:\Music", "Type=0"]}
        types = {"E:": 3, "F:": 3, "Z:": 4}
        with mock.patch.object(xproc, "_IS_NT", True), mock.patch.object(xproc, "_real", side_effect=lambda p: p), \
                mock.patch.object(xproc, "_drive_type", side_effect=lambda root: types.get(root[:2].upper(), 0)):
            for cache, shared, table in ((r"E:\BeamNG.Earth\cache", True, shares),
                                         (r"F:\cache", False, shares),
                                         (r"F:\cache", False, {}),
                                         (r"F:\cache", True, None),             # (the list cannot be read)
                                         (r"Z:\cache", True, {}),                # (a mapped network drive)
                                         (r"\\nas\share\cache", True, {})):
                with self.subTest(cache=cache, table=table), mock.patch.object(xproc, "_lanman_shares",
                                                                              return_value=table):
                    self.assertEqual(xproc._shared(cache), shared)

    def test_a_network_file_system_elsewhere(self):
        mounts = ("/dev/sda1 / ext4 rw 0 0\n"
                  "nas:/vol /mnt/nas nfs4 rw 0 0\n"
                  "//nas/share /mnt/smb cifs rw 0 0\n"
                  "/dev/sdb1 /mnt/usb ext4 rw 0 0\n")
        with mock.patch.object(xproc, "_IS_NT", False), mock.patch.object(xproc, "_real", side_effect=lambda p: p):
            for cache, shared in (("/mnt/nas/cache", True), ("/mnt/smb/x/cache", True), ("/mnt/usb/cache", False),
                                  ("/home/u/cache", False), ("/mnt/nasty/cache", False)):
                with self.subTest(cache=cache):
                    self.assertEqual(xproc._shared(cache, mounts), shared)
            self.assertTrue(xproc._shared("/x", None) in (True, False))


class PruneGrammarTest(_Local, unittest.TestCase):
    """Codex 1672 r2 P1: the prune removed every old file of every folder in the local one. Now only lock and claim
    files named as where() names them, in a shard folder named as where() names it; nothing else, however old."""

    def setUp(self):
        self.local_on()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def old(self, p, body=b""):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(body)
        t = time.time() - 2 * xproc.LOCAL_KEEP_S
        os.utime(p, (t, t))
        return p

    @symlinks.needed

    def test_only_its_own_lock_and_claim_files_go(self):
        lock = self.old(xproc.where(os.path.join(self.dir, "dem", "locks", "a-1-2.lock")))
        claim = self.old(xproc.where(os.path.join(self.dir, "decoded", "v4", "15", "9727.f32z.claim")))
        shard = os.path.dirname(lock)
        keep = [self.old(os.path.join(self.local, "data", "old.csv")),                        # another folder
                self.old(os.path.join(shard, "notes.txt")),                                    # not a lock, in a shard
                self.old(os.path.join(shard, "0123456789abcdef-report.csv")),                  # the prefix, not a lock
                self.old(os.path.join(shard, "short-x.lock")),                                 # not a hash prefix
                self.old(os.path.join(self.local, "data", "0123456789abcdef-x.lock")),         # a lock's name elsewhere
                self.old(os.path.join(self.local, "abc", "0123456789abcdef-x.lock")),          # not a shard's name
                self.old(os.path.join(self.local, "0123456789abcdef-x.lock"))]                 # at the top
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        keep.append(self.old(os.path.join(outside, "0123456789abcdef-y.lock")))
        os.symlink(outside, os.path.join(self.local, "cd"))                                    # a shard's name, a link
        self.assertEqual(xproc.prune_local(), 2)
        self.assertFalse(os.path.exists(lock))
        self.assertFalse(os.path.exists(claim))
        for p in keep:
            self.assertTrue(os.path.exists(p), p)


@unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "a folder denied by its mode")
class UnwritableGuardsTest(_Servers, unittest.TestCase):
    """Codex 1672 r2 P2 #4: the local folder took the probe file but its guards folder (or an existing shard) did not:
    take() worked unlocked, no lock file at all. Probed too: the locks stay beside their work."""

    def setUp(self):
        self.servers_setup()
        user = os.getuid() if hasattr(os, "getuid") else 0
        self.d = os.path.join(self.temp_b, f"bnge-xproc-{user}", "locks")

    def denied(self, sub):
        p = os.path.join(self.d, sub)
        os.makedirs(p)
        os.chmod(p, 0o500)
        self.addCleanup(os.chmod, p, 0o700)

    def check(self):
        with self.assertLogs("earthd.xproc", "WARNING"):
            self.assertIsNone(self.here(self.cache, "on", self.temp_b))
        work = os.path.join(self.cache, "dem", "locks", "x.lock")
        self.assertTrue(xproc.take(work))
        self.assertTrue(os.path.exists(work), "the lock made beside its work")
        xproc.release(work)

    def test_an_unwritable_guards_folder(self):
        self.denied(xproc.GUARDS)
        self.check()

    def test_an_unwritable_shard(self):
        self.denied("7f")
        self.check()

    def test_an_unopenable_guard_file(self):
        os.makedirs(os.path.join(self.d, xproc.GUARDS))
        g = os.path.join(self.d, xproc.GUARDS, "17.guard")
        open(g, "w").close()
        os.chmod(g, 0o400)
        self.check()


class PruneRaceTest(_Local, unittest.TestCase):
    """Codex 1672 r1 P2 #2: prune_local read a day-old lock's age, a worker took the lock over (stale) before the
    prune went on, and the prune removed the new holder's lock."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self.forget_held, self.dir)
        self.local_on()
        self.addCleanup(self.forget_held, self.local)

    def test_a_lock_taken_over_meanwhile_is_kept(self):
        work = os.path.join(self.dir, "dem", "locks", "a.lock")
        q = xproc.where(work)
        os.makedirs(os.path.dirname(q), exist_ok=True)
        with open(q, "w") as fh:
            fh.write("1 0 999999 tok-old")
        t = time.time() - 2 * xproc.LOCAL_KEEP_S
        os.utime(q, (t, t))
        real = os.stat
        took = []

        def stat(p, *a, **kw):
            st = real(p, *a, **kw)
            if not took and os.fspath(p) == q:
                took.append(None)
                took[0] = xproc.take(work)          # (the worker, between the prune's look and its remove)
            return st
        with mock.patch("os.stat", stat):
            xproc.prune_local()
        self.assertEqual(took, [True])
        self.assertTrue(os.path.exists(q), "the new holder's lock was removed")
        with xproc._HELD_LOCK:
            mine = xproc._HELD.get(q)
        self.assertEqual(xproc._token(work), mine)
        xproc.release(work)

    def test_an_old_one_is_still_removed(self):
        work = os.path.join(self.dir, "dem", "locks", "b.lock")
        q = xproc.where(work)
        os.makedirs(os.path.dirname(q), exist_ok=True)
        open(q, "w").close()
        t = time.time() - 2 * xproc.LOCAL_KEEP_S
        os.utime(q, (t, t))
        guard = xproc._guard_path(q)
        self.assertTrue(guard.startswith(os.path.join(self.local, xproc.GUARDS) + os.sep), guard)
        with xproc._guard(q):
            pass
        os.utime(guard, (t, t))
        self.assertEqual(xproc.prune_local(), 1)
        self.assertFalse(os.path.exists(q))
        self.assertTrue(os.path.exists(guard), "a guard file is never pruned")


@unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "a folder denied by its mode")
class UnwritableLocalTest(_Servers, unittest.TestCase):
    """Codex 1672 r1 P2 #3: an existing local folder that cannot be written in kept every lock unmade (take: True,
    no lock) and the DEM mirror unwritten. Probed at the start: the locks stay beside their work, said loudly."""

    def setUp(self):
        self.servers_setup()

    def test_an_unwritable_local_folder_keeps_the_locks_in_the_cache(self):
        user = os.getuid() if hasattr(os, "getuid") else 0
        d = os.path.join(self.temp_b, f"bnge-xproc-{user}", "locks")
        os.makedirs(d)
        os.chmod(d, 0o500)
        self.addCleanup(os.chmod, d, 0o700)
        with self.assertLogs("earthd.xproc", "WARNING"):
            self.assertIsNone(self.here(self.cache, "on", self.temp_b))
        work = os.path.join(self.cache, "dem", "locks", "x.lock")
        self.assertTrue(xproc.take(work))
        self.assertTrue(os.path.exists(work), "the lock made beside its work")
        xproc.release(work)


class AutoDestinationTest(unittest.TestCase):
    """Codex 1672 r1 P2 #4: auto moves the locks only to a local drive (the temporary folder's drive type asked
    too: a share or a mapped network drive is not local; a type that cannot be told: not moved). Windows' answers
    stood in for (_IS_NT, _drive_type, seek_penalty, _real), so this runs everywhere."""

    def rule(self, cache, temp, types, seek=True):
        with mock.patch.object(xproc, "_IS_NT", True), \
                mock.patch.object(xproc, "_real", side_effect=lambda p: p), \
                mock.patch.object(xproc, "_drive_type", side_effect=lambda root: types.get(root[:2].upper(), 0)), \
                mock.patch.object(xproc, "seek_penalty", return_value=seek), \
                mock.patch("tempfile.gettempdir", return_value=temp):
            return xproc._apart_and_slow(cache)

    def test_a_local_hard_disk_and_a_local_temporary_folder(self):
        self.assertTrue(self.rule(r"E:\BeamNG.Earth\cache", r"C:\Users\u\AppData\Local\Temp", {"E:": 3, "C:": 3}))
        self.assertTrue(self.rule(r"E:\cache", r"C:\Temp", {"E:": 2, "C:": 3}, seek=None))

    def test_a_temporary_folder_on_a_mapped_network_drive(self):
        self.assertFalse(self.rule(r"E:\cache", r"Z:\Temp", {"E:": 3, "Z:": 4}))

    def test_a_temporary_folder_on_a_share(self):
        self.assertFalse(self.rule(r"E:\cache", r"\\nas\tmp\Temp", {"E:": 3}))

    def test_a_temporary_folders_drive_that_cannot_be_told(self):
        self.assertFalse(self.rule(r"E:\cache", r"C:\Temp", {"E:": 3, "C:": 0}))
        self.assertFalse(self.rule(r"E:\cache", r"C:\Temp", {"E:": 3, "C:": 1}))

    def test_the_cache_rules_as_before(self):
        self.assertFalse(self.rule(r"E:\cache", r"C:\Temp", {"E:": 3, "C:": 3}, seek=False))       # an SSD
        self.assertFalse(self.rule(r"E:\cache", r"C:\Temp", {"E:": 4, "C:": 3}))                   # a network drive
        self.assertFalse(self.rule(r"C:\cache", r"C:\Temp", {"C:": 3}))                            # the same drive
        self.assertFalse(self.rule(r"\\nas\share\cache", r"C:\Temp", {"C:": 3}))                   # a share


class RouteKeyTest(unittest.TestCase):
    def test_the_decisions_through_the_launchers_server_variable_key_nothing(self):
        """Codex 1672 r1 P3 #5: earthd replaces both at the start, so their values in BNGE_SERVER_ENV are never
        read; they must not key the blocks either."""
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("BNGE_", "BNE_"))}
        with mock.patch.dict(os.environ, clean, clear=True):
            base = blockcache.env_key()
            for text in (xproc.LOCAL_ENV + "=/x", xproc.ROOT_ENV + "=/y",
                         f"{xproc.LOCAL_ENV}=/x {xproc.ROOT_ENV}=/y {xproc.SWITCH_ENV}=on"):
                with self.subTest(text=text), mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": text}):
                    self.assertEqual(blockcache.env_key(), base)
            with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "BNGE_LIDARZ=off"}):
                lz = blockcache.env_key()
            with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": f"BNGE_LIDARZ=off {xproc.LOCAL_ENV}=/x"}):
                self.assertEqual(blockcache.env_key(), lz)


class OffCostTest(unittest.TestCase):
    """Codex 1672 r1 P3 #6: with the locks beside their work a wait polls no where()/_local_dir() per look."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_wait_maps_its_lock_once(self):
        lock = os.path.join(self.dir, "y.npz.lock")
        with open(lock, "w") as fh:                 # (a live holder: this process's parent, as urgent)
            fh.write(f"1 0 {os.getppid()} tok-held")
        calls = []
        real_where, real_local = xproc.where, xproc._local_dir
        with mock.patch.object(xproc, "_LOCAL", [None, True, None]), \
                mock.patch.object(xproc, "where", side_effect=lambda p: calls.append("w") or real_where(p)), \
                mock.patch.object(xproc, "_local_dir", side_effect=lambda: calls.append("l") or real_local()):
            got = xproc.once(lock, lambda: None, 0.5)
        self.assertEqual(got, (None, False))
        self.assertLessEqual(calls.count("w"), 1, calls)
        self.assertLessEqual(calls.count("l"), 1, calls)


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
