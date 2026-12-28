"""A block worker ends with its server on Linux and macOS, also when the server was gone before the worker's init() ran.

The server and its worker are real processes (multiprocessing spawn, as earthd's pools). Both, and multiprocessing's
resource tracker, hold the write end of the test's pipe (their stdout): its end of file means that all of them are gone.
(Windows: test_process_lifecycle.)
"""
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

OUTLIVED_S = 12.0       # a worker still there this long after its init() has outlived its server (it then ends itself)


def say(text):
    print(text, flush=True)


def worker(cache, orphan):
    import blockworker
    say("started")
    if orphan:          # (a slow start: init() runs once the server is gone)
        server, deadline = multiprocessing.parent_process().pid, time.monotonic() + 30
        while os.getppid() == server and time.monotonic() < deadline:
            time.sleep(0.02)
        say("orphaned" if os.getppid() != server else "the server never ended")
    blockworker.init(cache, True, False, False, False, False, None)
    if not orphan:      # (past the guard's poll: it must not take a living server for a dead one)
        time.sleep(blockworker.PARENT_POLL_S + 1.0)
        say("kept")
    time.sleep(OUTLIVED_S)
    say("outlived")


def server(cache, orphan):
    multiprocessing.get_context("spawn").Process(target=worker, args=(cache, orphan)).start()
    time.sleep(60)      # (killed by the test long before)


@unittest.skipIf(os.name == "nt", "POSIX re-parenting; Windows: test_process_lifecycle")
class WorkerOrphanTest(unittest.TestCase):
    def run_server(self, orphan, kill_at):
        """Everything the server's processes said until the last of them was gone; the server killed at kill_at."""
        with tempfile.TemporaryDirectory(prefix="bnge-orphan-test-") as cache:
            p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--server", cache, str(int(orphan))],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            said = []
            try:
                for line in p.stdout:
                    said.append(line.strip())
                    if said[-1] == kill_at:
                        break
            finally:
                p.kill()
            said += p.communicate(timeout=60)[0].split("\n")
        self.assertIn(kill_at, said)
        return said

    def test_a_worker_whose_server_died_before_init_exits(self):
        said = self.run_server(True, "started")
        self.assertIn("orphaned", said)
        self.assertNotIn("Traceback (most recent call last):", said)
        self.assertNotIn("outlived", said)

    def test_a_worker_stays_with_its_server_and_exits_after_it(self):
        said = self.run_server(False, "kept")
        self.assertNotIn("Traceback (most recent call last):", said)
        self.assertNotIn("outlived", said)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--server"]:
        server(sys.argv[2], sys.argv[3] == "1")
    else:
        unittest.main()
