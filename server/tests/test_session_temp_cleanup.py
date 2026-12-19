"""Tests for sweeping orphaned session scratch directories without removing active files."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import earthd  # noqa: E402
import maptiles as maptilesmod  # noqa: E402


class SessionTempSweepTest(unittest.TestCase):
    def test_sweep_temp_clutter_cleans_aged_scratch_and_legacy_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old_roadsg = root / ".roadsg-old"
            fresh_roadsg = root / ".roadsg-fresh"
            old_late_dir = root / ".late-old"
            late_dir = root / "late_scratch"
            old_map = root / maptilesmod.OLD_MAP_DIRS[0]
            for d in (old_roadsg, fresh_roadsg, old_late_dir, late_dir, old_map):
                d.mkdir(parents=True, exist_ok=True)
            old_late_f = late_dir / "orphan.cdae"
            fresh_late_f = late_dir / "active.cdae"
            legacy_ter = root / "terrain_old.ter"
            for f in (old_late_f, fresh_late_f, legacy_ter, old_map / "tile.png"):
                f.write_bytes(b"1234")

            wall = time.time()
            os.utime(old_roadsg, (wall - 1200.0, wall - 1200.0))
            os.utime(fresh_roadsg, (wall - 10.0, wall - 10.0))
            os.utime(old_late_dir, (wall - 1200.0, wall - 1200.0))
            os.utime(old_late_f, (wall - 1200.0, wall - 1200.0))
            os.utime(fresh_late_f, (wall - 10.0, wall - 10.0))
            os.utime(legacy_ter, (wall - 7200.0, wall - 7200.0))
            os.utime(old_map / "tile.png", (wall - 7200.0, wall - 7200.0))
            os.utime(old_map, (wall - 7200.0, wall - 7200.0))

            srv = object.__new__(earthd.Server)
            srv.root = str(root)
            srv.out_dir = str(root)
            srv._rmtree_outside = lambda p, later=False: __import__("shutil").rmtree(p, ignore_errors=True)
            srv._remove = lambda p: os.remove(p)

            with mock.patch("threading.Thread") as th_cls:
                th_cls.return_value.start.side_effect = lambda: th_cls.call_args[1]["target"]()
                srv._sweep_temp_clutter(no_game=False)

            self.assertFalse(old_roadsg.exists())
            self.assertFalse(old_late_dir.exists())
            self.assertTrue(fresh_roadsg.exists())
            self.assertFalse(old_late_f.exists())
            self.assertTrue(fresh_late_f.exists())
            self.assertFalse(legacy_ter.exists())
            self.assertFalse(old_map.exists())


if __name__ == "__main__":
    unittest.main()
