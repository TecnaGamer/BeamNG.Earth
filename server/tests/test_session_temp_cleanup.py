"""Scratch folders killed road processes left are swept, never one a live process works in (scratchdir, PR #1662)."""
import asyncio
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import earthd  # noqa: E402
import scratchdir  # noqa: E402

HOLD = """import sys
sys.path.insert(0, sys.argv[1])
import scratchdir
with scratchdir.owned(".roadsg-", sys.argv[2]) as d:
    print(d, flush=True)
    sys.stdin.read()
"""


def age(path, s):
    t = time.time() - s
    os.utime(path, (t, t))


class ScratchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def names(self):
        return sorted(os.listdir(self.root))

    def folder(self, name, s):
        d = os.path.join(self.root, name)
        os.makedirs(d)
        f = os.path.join(d, "a.json")
        Path(f).write_bytes(b"1234")
        age(f, s)
        age(d, s)
        return d

    def test_owned_folder_goes_at_the_end(self):
        with scratchdir.owned(".late-", self.root) as d:
            Path(d, "x").write_bytes(b"1")
            self.assertEqual(self.names(), [os.path.basename(d), os.path.basename(d) + scratchdir.OWN])
            self.assertEqual(os.listdir(d), ["x"], "nothing of ours in it: a build publishes every file there")
        self.assertEqual(self.names(), [])
        with self.assertRaises(ValueError), scratchdir.owned(".late-", self.root):
            raise ValueError
        self.assertEqual(self.names(), [])

    def test_a_live_process_keeps_its_folder_however_old(self):
        p = subprocess.Popen([sys.executable, "-c", HOLD, str(HERE), self.root], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        try:
            d = p.stdout.readline().strip()
            self.assertTrue(os.path.isdir(d))
            for path in (d, d + scratchdir.OWN):
                age(path, 10 * 86400)
            self.assertEqual(scratchdir.sweep(self.root), 0)
            self.assertTrue(os.path.isdir(d), "a build of hours: its folder's time never moves, its lock is held")
            p.kill()
            p.wait(10)
            self.assertEqual(scratchdir.sweep(self.root), 1)
            self.assertEqual(self.names(), [])
        finally:
            p.kill()
            p.wait(10)
            p.stdin.close()
            p.stdout.close()

    def test_young_owner_file_is_left(self):
        d = self.folder(".late-abcdefgh", 10)
        Path(d + scratchdir.OWN).write_bytes(b"")       # (its process may be about to lock it)
        self.assertEqual(scratchdir.sweep(self.root), 0)
        age(d + scratchdir.OWN, 2 * scratchdir.AGE_S)
        self.assertEqual(scratchdir.sweep(self.root), 1)

    def test_older_versions_folders_go_after_a_day_unchanged(self):
        self.folder(".roadsg-oldoldol", 2 * 86400)
        busy = self.folder(".roadsg-busybusy", 2 * 86400)
        age(os.path.join(busy, "a.json"), 60)               # (a file written while the folder's own time stands)
        self.folder(".roadsg-freshfre", 3600)
        self.assertEqual(scratchdir.sweep(self.root), 1)
        self.assertEqual(self.names(), [".roadsg-busybusy", ".roadsg-freshfre"])

    def test_only_our_names(self):
        for name in ("20261223-205123-1973", ".roadsg-notours-x", ".late-", "maptiles2", ".trash"):
            self.folder(name, 30 * 86400)
        target = tempfile.TemporaryDirectory()
        self.addCleanup(target.cleanup)
        Path(target.name, "keep").write_bytes(b"1")
        try:
            os.symlink(target.name, os.path.join(self.root, ".late-linklink"), target_is_directory=True)
        except OSError:
            pass                                            # (Windows without the right to make links)
        before = self.names()
        self.assertEqual(scratchdir.sweep(self.root), 0)
        self.assertEqual(self.names(), before)
        self.assertTrue(os.path.exists(os.path.join(target.name, "keep")))

    def test_owner_file_alone_goes(self):
        p = os.path.join(self.root, ".late-abcdefgh" + scratchdir.OWN)
        Path(p).write_bytes(b"")
        age(p, 2 * scratchdir.AGE_S)
        scratchdir.sweep(self.root)
        self.assertEqual(self.names(), [])

    def server(self):
        srv = object.__new__(earthd.Server)
        srv.root = self.root
        srv.cache_dir = None
        return srv

    def test_server_sweep(self):
        self.folder(".roadsg-oldoldol", 2 * 86400)
        late = os.path.join(self.root, "late_scratch")
        os.makedirs(late)
        for name, s in (("orphan.cdae", 2 * scratchdir.SHARED_AGE_S), ("active.cdae", 600)):
            Path(late, name).write_bytes(b"1")
            age(os.path.join(late, name), s)
        Path(self.root, "terrain_x.ter").write_bytes(b"1")
        age(os.path.join(self.root, "terrain_x.ter"), 30 * 86400)
        self.server()._sweep_scratch()
        self.assertEqual(self.names(), ["late_scratch", "terrain_x.ter"])
        self.assertEqual(os.listdir(late), ["active.cdae"])

    def test_swept_again_now_and_then_while_running(self):
        srv = self.server()
        swept = []
        srv._sweep_scratch = lambda: swept.append(1)
        srv.stream_leases = mock.Mock(entries={})
        srv.expire_leases = lambda: 0
        srv._session_sweep_snapshot = lambda: ((), (), 0.0)
        now = [1000.0]
        with mock.patch.object(earthd.time, "monotonic", lambda: now[0]):
            for t, want in ((1000.0, 0), (1000.0 + earthd.SCRATCH_SWEEP_S - 1, 0),
                            (1000.0 + earthd.SCRATCH_SWEEP_S, 1), (1001.0 + earthd.SCRATCH_SWEEP_S, 1)):
                now[0] = t
                asyncio.run(srv.sweep_sessions_async())
                self.assertEqual(len(swept), want)


if __name__ == "__main__":
    unittest.main()
