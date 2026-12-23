"""heavylock: one heavy run (drivability, an eval build, the whole suite) at a time on the machine (#326)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import heavylock  # noqa: E402

TAKE = "import heavylock, sys, time; heavylock.take('probe'); print('held', flush=True); time.sleep(float(sys.argv[1]))"


class HeavyLockTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.lock = os.path.join(d, "heavy.lock")
        self.env = dict(os.environ, BNGE_HEAVY_LOCK_PATH=self.lock)
        self.env.pop(heavylock.ENV, None)

    def child(self, seconds, env=None):
        return subprocess.Popen([sys.executable, "-c", TAKE, str(seconds)], cwd=HERE, env=env or self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def mine(self):
        f = open(self.lock, "a+b")
        self.addCleanup(f.close)
        return f

    def test_one_holder_at_a_time_and_a_dead_one_frees_it(self):
        p = self.child(60)
        self.addCleanup(p.kill)
        self.assertEqual(p.stdout.readline().strip(), "held")
        f = self.mine()
        self.assertFalse(heavylock._try(f), "held by the other process")
        p.kill()                    # (killed hard: the operating system releases its lock)
        p.wait(30)
        for _ in range(100):
            if heavylock._try(f):
                break
            time.sleep(0.1)
        else:
            self.fail("not released with its holder")

    def test_a_waiter_says_who_holds_it_and_takes_it_after(self):
        os.environ["BNGE_HEAVY_LOCK_PATH"] = self.lock
        self.addCleanup(os.environ.pop, "BNGE_HEAVY_LOCK_PATH", None)
        f = self.mine()
        self.assertTrue(heavylock._try(f))
        with open(self.lock + ".who", "w", encoding="utf-8") as w:
            w.write('{"pid": 4242, "what": "drivability all sites", "since": "now"}')
        p = self.child(0)
        self.addCleanup(p.kill)
        time.sleep(1.0)
        self.assertIsNone(p.poll(), "waiting")
        f.close()                   # (released: the waiter takes it at its next try)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        self.assertIn("held by pid 4242 (drivability all sites", err)
        self.assertIn("held", out)

    def test_a_process_started_under_the_holder_takes_nothing(self):
        f = self.mine()
        self.assertTrue(heavylock._try(f))
        p = self.child(0, dict(self.env, **{heavylock.ENV: str(os.getpid())}))
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(out.strip(), "held", "no wait: its parent run holds the lock")


    def _here(self):
        was = {k: os.environ.get(k) for k in ("BNGE_HEAVY_LOCK_PATH", heavylock.ENV)}
        os.environ["BNGE_HEAVY_LOCK_PATH"] = self.lock
        os.environ.pop(heavylock.ENV, None)

        def back():
            heavylock.release()
            for k, v in was.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(back)

    def test_held_takes_it_for_its_body_and_gives_back_only_what_it_took(self):
        self._here()
        with heavylock.held("measure"):
            self.assertEqual(os.environ.get(heavylock.ENV), str(os.getpid()))
            with open(self.lock + ".who", encoding="utf-8") as w:
                self.assertEqual(json.load(w)["pid"], os.getpid())
            p = self.child(0, dict(os.environ))
            out, _err = p.communicate(timeout=60)
            self.assertEqual(out.strip(), "held", "its workers take nothing (inherited)")
        self.assertIsNone(os.environ.get(heavylock.ENV), "given back after the body")
        heavylock.take("the run")
        with heavylock.held("its measurement"):
            pass
        self.assertEqual(os.environ.get(heavylock.ENV), str(os.getpid()), "the run's own lock kept")

    def test_drivability_builds_sites_under_it(self):
        self._here()
        import drivability as dv
        seen = []
        with mock.patch.object(dv, "measure", lambda n: seen.append((n, os.environ.get(heavylock.ENV))) or n):
            self.assertEqual(list(dv.measure_all(["a", "b"], jobs=1)), ["a", "b"])
        self.assertEqual(seen, [("a", str(os.getpid())), ("b", str(os.getpid()))])
        self.assertIsNone(os.environ.get(heavylock.ENV))
        with mock.patch.object(heavylock, "held", wraps=heavylock.held) as held:
            with dv.site_pool("a test", 1) as pool:
                self.assertEqual(pool.submit(os.getenv, heavylock.ENV).result(), str(os.getpid()),
                                 "a site's worker started under it")
        held.assert_called_once()


    def test_a_session_with_a_heavy_test_to_run_takes_it_before_its_first_test(self):
        from types import SimpleNamespace

        def item(nodeid, heavy, skipped=False):
            marks = {heavylock.MARK: heavy, "skip": skipped}
            return SimpleNamespace(nodeid=nodeid, get_closest_marker=lambda name: object() if marks.get(name) else None)

        def session(*items):
            return SimpleNamespace(items=list(items), config=SimpleNamespace(option=SimpleNamespace(collectonly=False)))
        with mock.patch.object(heavylock, "take") as take:
            heavylock.pytest_collection_finish(session(item("test_a.py::T::t", False), item("test_b.py::H::t", True, True)))
            take.assert_not_called()
            heavylock.pytest_collection_finish(session(item("test_a.py::T::t", False), item("test_b.py::H::t", True)))
            take.assert_called_once_with("pytest test_b.py")


QUEUED = ("import heavylock, sys, time; heavylock.take(sys.argv[1]); print('held', sys.argv[1], time.time(), flush=True); "
          "time.sleep(float(sys.argv[2]))")
URGENT = ("import heavylock, sys, time; heavylock.take(sys.argv[1], urgent=True); print('held', sys.argv[1], time.time(), "
          "flush=True); time.sleep(float(sys.argv[2]))")
TURNS = ("import heavylock, sys, time; heavylock.take('build'); print('held build', flush=True); t = time.time(); "
         "[time.sleep(0.05) for _ in iter(lambda: bool(heavylock.queue()) or time.time() - t > 30, True)]; "
         "print('gave', heavylock.turn('build'), time.time(), flush=True); print('again', time.time(), flush=True)")
YIELDS = ("import heavylock, sys, time\n"
          "heavylock.take('build')\n"
          "print('held build', flush=True)\n"
          "def suspend():\n"
          "    print('suspend', flush=True)\n"
          "    return 'tok'\n"
          "def resume(tok):\n"
          "    print('resume %s held %s' % (tok, heavylock._held is not None), flush=True)\n"
          "t = time.time()\n"
          "while time.time() - t < 30:\n"
          "    dt = heavylock.yield_to_urgent(suspend, resume, 'build')\n"
          "    if dt:\n"
          "        print('paused %.2f' % dt, flush=True)\n"
          "        break\n"
          "    time.sleep(0.05)\n")


class QueueTest(unittest.TestCase):
    """First come, first served (#419): the runs waiting take the lock in the order they came, whoever tries first."""

    def setUp(self):
        d = tempfile.mkdtemp()
        self.lock = os.path.join(d, "heavy.lock")
        self.env = dict(os.environ, BNGE_HEAVY_LOCK_PATH=self.lock)
        self.env.pop(heavylock.ENV, None)
        was = {k: os.environ.get(k) for k in ("BNGE_HEAVY_LOCK_PATH", heavylock.ENV)}
        os.environ["BNGE_HEAVY_LOCK_PATH"] = self.lock
        os.environ.pop(heavylock.ENV, None)

        def back():
            heavylock.release()
            for k, v in was.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(back)

    def run_child(self, code, *args):
        p = subprocess.Popen([sys.executable, "-c", code, *map(str, args)], cwd=HERE, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(p.kill)
        return p

    def mine(self):
        f = open(self.lock, "a+b")
        self.addCleanup(f.close)
        self.assertTrue(heavylock._try(f))
        return f

    def wait_queued(self, n):
        for _ in range(400):
            if len(heavylock.queue()) >= n:
                return
            time.sleep(0.05)
        self.fail("not queued")

    def test_the_waiters_take_it_in_the_order_they_came(self):
        f = self.mine()
        first = self.run_child(QUEUED, "first", 0.5)
        self.wait_queued(1)
        second = self.run_child(QUEUED, "second", 0)
        self.wait_queued(2)
        self.assertEqual([i["what"] for _n, i in heavylock.queue()], ["first", "second"])
        f.close()
        t1 = float(first.communicate(timeout=60)[0].split()[2])
        out, err = second.communicate(timeout=60)
        self.assertGreaterEqual(float(out.split()[2]), t1, "the second after the first")
        self.assertIn("2 of 2 in the queue; ahead: pid %d (first" % first.pid, err)
        self.assertEqual(heavylock.queue(), [], "the tickets gone with their turns")

    def test_a_dead_waiters_ticket_is_dropped(self):
        f = self.mine()
        gone = self.run_child(QUEUED, "gone", 0)
        self.wait_queued(1)
        gone.kill()                 # (killed while it waits: its ticket stays on disk)
        gone.wait(30)
        later = self.run_child(QUEUED, "later", 0)
        for _ in range(400):        # (the dead one's ticket dropped by whoever reads the queue: here, or the later one)
            if [i["what"] for _n, i in heavylock.queue()] == ["later"]:
                break
            time.sleep(0.05)
        else:
            self.fail(heavylock.queue())
        f.close()
        out, err = later.communicate(timeout=60)
        self.assertEqual(later.returncode, 0, err)
        self.assertIn("held later", out)

    def test_a_holder_gives_its_turn_to_a_queued_run(self):
        build = self.run_child(TURNS)
        self.assertEqual(build.stdout.readline().strip(), "held build")
        drive = self.run_child(QUEUED, "drivability", 0.5)
        out, err = drive.communicate(timeout=60)
        self.assertEqual(drive.returncode, 0, err)
        held_at = float(out.split()[2])
        b_out, b_err = build.communicate(timeout=60)
        lines = dict(line.split(" ", 1) for line in b_out.strip().splitlines())
        self.assertTrue(lines["gave"].startswith("True"), b_out + b_err)
        self.assertGreater(float(lines["again"]), held_at, "the build again after the drivability run")

    def test_an_urgent_run_goes_ahead_of_the_queue(self):
        f = self.mine()
        first = self.run_child(QUEUED, "first", 0.2)
        self.wait_queued(1)
        urgent = self.run_child(URGENT, "iter", 0.2)
        self.wait_queued(2)
        self.assertEqual([i["what"] for _n, i in heavylock.queue()], ["iter", "first"], "urgent first")
        self.assertTrue(heavylock.preempt_requested())
        f.close()
        out_u, err_u = urgent.communicate(timeout=60)
        out_f, err_f = first.communicate(timeout=60)
        self.assertEqual(urgent.returncode, 0, err_u)
        self.assertEqual(first.returncode, 0, err_f)
        self.assertLess(float(out_u.split()[2]), float(out_f.split()[2]), "the urgent run held it first")

    def test_a_patient_holder_suspends_releases_and_resumes_for_an_urgent_run(self):
        build = self.run_child(YIELDS)
        self.assertEqual(build.stdout.readline().strip(), "held build")
        urgent = self.run_child(URGENT, "iter", 0.3)
        out_u, err_u = urgent.communicate(timeout=60)
        self.assertEqual(urgent.returncode, 0, err_u)
        b_out, b_err = build.communicate(timeout=60)
        self.assertEqual(build.returncode, 0, b_err)
        lines = b_out.strip().splitlines()
        self.assertIn("suspend", lines)
        self.assertTrue(any(line.startswith("resume tok held True") for line in lines), b_out + b_err)
        paused = float(next(line for line in lines if line.startswith("paused ")).split()[1])
        self.assertGreaterEqual(paused, 0.25, "waited for the urgent run while suspended and released")

    def test_no_urgent_run_no_pause(self):
        heavylock.take("me")
        self.addCleanup(heavylock.release)
        tok = []
        self.assertEqual(heavylock.yield_to_urgent(lambda: tok.append("s") or "t",
                                                   lambda t: tok.append("r"), "me"), 0.0)
        self.assertEqual(tok, [])
        self.assertIsNotNone(heavylock._held)

    def test_no_turn_given_with_nobody_queued(self):
        heavylock.take("me")
        self.assertFalse(heavylock.turn("me"))
        self.assertIsNotNone(heavylock._held)
        heavylock.release()
        self.assertIsNone(heavylock._held)
        self.assertNotIn(heavylock.ENV, os.environ)


class RoomTest(unittest.TestCase):
    """room: a site waits while the machine can't commit what it still needs (#572)."""

    def test_a_site_waits_while_the_commit_is_short_and_says_so(self):
        import io
        free = iter([1.0, 1.5, 3.0])
        out = io.StringIO()
        with mock.patch.object(heavylock, "free_gb", lambda: next(free)), \
                mock.patch.object(heavylock, "own_gb", lambda: 0.5), mock.patch.object(heavylock, "WAIT_S", 0.0):
            waited = heavylock.room(2.6, "site x", out)
        self.assertGreaterEqual(waited, 0.0)
        said = out.getvalue()
        self.assertIn("site x waits: 1.0 GB free to commit, it needs 2.1 GB more", said)
        self.assertIn("site x goes on", said)
        with self.assertRaises(StopIteration):
            next(free)              # (it asked until the third reading, which had room)

    def test_what_the_process_holds_counts_toward_the_site(self):
        import io
        out = io.StringIO()
        with mock.patch.object(heavylock, "free_gb", lambda: 1.0), mock.patch.object(heavylock, "own_gb", lambda: 2.0):
            heavylock.room(2.6, "site y", out)              # (a worker holding its last site's 2 GB needs 0.6 more)
        self.assertEqual(out.getvalue(), "")
        with mock.patch.object(heavylock, "free_gb", lambda: 1.0), mock.patch.object(heavylock, "own_gb", lambda: 2.0):
            with mock.patch.object(heavylock, "WAIT_S", 0.0), mock.patch.object(heavylock.time, "sleep",
                                                                                 side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    heavylock.room(2.6, "a side", out, held=0.0)    # (a process yet to start holds nothing)
        self.assertIn("a side waits", out.getvalue())

    def test_this_process_holds_some_of_what_the_machine_commits(self):
        self.assertGreater(heavylock.own_gb(), 0.0)
        self.assertGreater(heavylock.free_gb(), 0.0)


if __name__ == "__main__":
    unittest.main()
