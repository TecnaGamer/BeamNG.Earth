"""What the worker processes no longer do at their start: hash every source again, run the server's script again."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import revisit

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SourceId(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)       # (what a test or share_source_id sets is gone after it)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(revisit.SOURCE_ENV, None)

    def test_shared_source_id_is_the_made_one(self):
        made = revisit.source_id(HERE)
        self.assertEqual(revisit.known_source_id(HERE), made)
        revisit.share_source_id()
        stamp, _, sid = os.environ[revisit.SOURCE_ENV].partition(":")
        self.assertEqual((sid, stamp), (made, revisit._source_stamp(HERE)))
        with mock.patch.object(revisit, "source_id", lambda here: "made again"):
            self.assertEqual(revisit.known_source_id(HERE), made)

    def test_other_files_or_damaged_value_make_it_again(self):
        with tempfile.TemporaryDirectory() as d:
            def write(text):
                with open(os.path.join(d, "a.py"), "w", encoding="utf-8") as f:
                    f.write(text)
            write("x = 1\n")
            stamp = revisit._source_stamp(d)
            os.environ[revisit.SOURCE_ENV] = f"{stamp}:{'0' * 40}"
            self.assertEqual(revisit.known_source_id(d), "0" * 40)
            write("x = 12\n")
            self.assertEqual(revisit.known_source_id(d), revisit.source_id(d))
            self.assertNotEqual(revisit.known_source_id(d), "0" * 40)
            for v in ("", ":", stamp, f"{stamp}:short"):
                with self.subTest(v):
                    os.environ[revisit.SOURCE_ENV] = v
                    self.assertEqual(revisit.known_source_id(d), revisit.source_id(d))


# (parent: starts the pool the way its first argument says; the script says each time it is run, and where)
SCRIPT = """
import os, sys
sys.path.insert(0, {here!r})
print("script run in", "parent" if __name__ == "__main__" else "child", flush=True)
if __name__ == "__main__":
    import multiprocessing, pools
    if sys.argv[1] != "plain":
        pools.skip_main_reimport(); pools.skip_main_reimport()
    ctx = multiprocessing.get_context("spawn")
    if sys.argv[1] == "worker":
        import blockworker
        with_state = (sys.argv[2], True, False, False, False, False, None)      # (offline, no roads, no grading)
        pool = pools.RespawningPool("test", 1, mp_context=ctx, initializer=blockworker.init, initargs=with_state)
        try:
            print("answer", pool.submit(blockworker.plan_cell, 1, 47.0, 8.0, (14, 1, 2)).result(timeout=80), flush=True)
        finally:
            pool.shutdown()
    else:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(1, mp_context=ctx) as ex:
            print("answer", ex.submit(os.path.basename, "a/b").result(), flush=True)
"""


class MainScript(unittest.TestCase):
    def run_script(self, *args):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            p = os.path.join(d, "script.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write(SCRIPT.format(here=HERE))
            cache = os.path.join(d, "cache")
            os.mkdir(cache)
            r = subprocess.run([sys.executable, p, *args, cache], capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        return r.stdout

    def test_workers_do_not_run_the_script_again(self):
        for how, runs in (("skip", 0), ("plain", 1)):       # (plain: what multiprocessing does by itself)
            with self.subTest(how):
                out = self.run_script(how)
                self.assertEqual(out.count("in child"), runs, out)
                self.assertIn("answer b", out)

    def test_a_block_worker_answers_without_the_script(self):
        """The server's own pool, its initializer (blockworker.init) and one of its jobs, which reads the state the
        initializer made: nothing in them needs the parent's script."""
        out = self.run_script("worker")
        self.assertNotIn("in child", out)
        self.assertIn("answer False", out)      # (plan_cell with the grading off: no plans)


if __name__ == "__main__":
    unittest.main()
