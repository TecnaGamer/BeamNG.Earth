"""heavylock: one heavy run (drivability, an eval build, the whole suite) at a time on the machine (#326)."""
import os
import subprocess
import sys
import tempfile
import time
import unittest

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


if __name__ == "__main__":
    unittest.main()
