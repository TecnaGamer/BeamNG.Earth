"""Tests for Windows mapdata-mirror delete-share mapping, orphan sweep, and worker pruning."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import mapdata  # noqa: E402


class MirrorPruneFixTest(unittest.TestCase):
    def test_prune_mirror_accounts_only_freed_bytes_and_sweeps_orphans(self):
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                dirs = []
                for idx in range(3):
                    d = mroot / f"entry_{idx}"
                    d.mkdir(parents=True)
                    (d / mapdata.PACK_FILE).write_bytes(b"x" * 60000)
                    (d / "ok").write_text("1", encoding="ascii")
                    mt = 1000.0 + idx * 10.0
                    os.utime(d / "ok", (mt, mt))
                    dirs.append(d)

                real_remove = os.remove
                real_unlink = os.unlink

                def make_locked(real_fn):
                    def locked(p, *a, **kw):
                        if Path(p) == dirs[0] / mapdata.PACK_FILE:
                            raise PermissionError("simulated Windows mmap lock")
                        return real_fn(p, *a, **kw)
                    return locked

                with mock.patch("os.remove", side_effect=make_locked(real_remove)), \
                        mock.patch("os.unlink", side_effect=make_locked(real_unlink)):
                    removed = mapdata.prune_mirror(td)

                # entry_0's ok marker is unlinked, its locked 60 KB pack.bin stays counted, so entry_1 and entry_2
                # are evicted to bring actual disk usage under 80 KB (0.8 * 100 KB).
                self.assertFalse((dirs[0] / "ok").exists())
                self.assertTrue((dirs[0] / mapdata.PACK_FILE).exists())
                self.assertGreaterEqual(removed, 2)
                self.assertFalse(dirs[1].exists())
                self.assertFalse(dirs[2].exists())

                # Once entry_0's mapping is released and new data pushes over cap, the orphaned pack.bin folder goes first.
                d3 = mroot / "entry_3"
                d3.mkdir(parents=True)
                (d3 / mapdata.PACK_FILE).write_bytes(b"y" * 60000)
                (d3 / "ok").write_text("1", encoding="ascii")
                os.utime(d3 / "ok", (2000.0, 2000.0))

                removed2 = mapdata.prune_mirror(td)
                self.assertEqual(removed2, 1)
                self.assertFalse(dirs[0].exists())
                self.assertTrue(d3.exists())

    def test_worker_process_mirror_note_triggers_serialized_prune(self):
        with tempfile.TemporaryDirectory() as td:
            md = object.__new__(mapdata.MapData)
            md.cache_dir = td
            called = []
            md._mirror_prune = lambda: called.append(1)

            fake_proc = mock.Mock()
            fake_proc.name = "SpawnPoolWorker-3"
            with mock.patch("multiprocessing.current_process", return_value=fake_proc), \
                    mock.patch.object(mapdata.MapData, "_mirror_written", mapdata.MIRROR_MB * 1e6), \
                    mock.patch.object(mapdata.MapData, "_mirror_pruned", -1e9):
                with mock.patch("threading.Thread") as th_cls:
                    th_cls.return_value.start.side_effect = lambda: th_cls.call_args[1]["target"]()
                    md._mirror_note(1024)
                    self.assertEqual(len(called), 1)
                    self.assertTrue((Path(td) / "mapdata-mirror" / ".pruned").exists())

                    # Immediate second trigger from another worker respects the shared .pruned stamp.
                    mapdata.MapData._mirror_written = mapdata.MIRROR_MB * 1e6
                    mapdata.MapData._mirror_pruned = -1e9
                    md._mirror_note(1024)
                    self.assertEqual(len(called), 1)

    def test_unpack_uses_open_read_and_releases_small_mapping(self):
        import numpy as np
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, mapdata.PACK_FILE)
            arr = np.arange(16, dtype=np.int32)
            hdr, _ = mapdata._pack(p, {"a": arr})
            with mock.patch.object(mapdata.revisitpack, "_open_read", wraps=mapdata.revisitpack._open_read) as m_open:
                view = mapdata._unpack(p, hdr)
            self.assertEqual(m_open.call_count, 1)
            np.testing.assert_array_equal(view["a"], arr)
            os.remove(p)
            self.assertFalse(os.path.exists(p))

    def _truncated_pack(self, td):
        """A pack: a large kept (mapped) array, then one whose header offset is past the end of the file."""
        import numpy as np
        p = os.path.join(td, mapdata.PACK_FILE)
        hdr, _ = mapdata._pack(p, {"big": np.zeros(100000, np.uint8), "small": np.arange(4, dtype=np.int32)})
        hdr[1][3] = 10 ** 9
        return p, hdr

    def test_unpack_bad_header_after_kept_view_is_valueerror(self):
        with tempfile.TemporaryDirectory() as td:
            p, hdr = self._truncated_pack(td)
            with self.assertRaises(ValueError):
                mapdata._unpack(p, hdr)

    def test_mirror_load_truncated_pack_returns_none(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            p, hdr = self._truncated_pack(td)
            md = object.__new__(mapdata.MapData)
            md.cache_dir = td
            lay = os.path.join(td, "mapdata", "1", "2", "3", "roads.npz")
            os.makedirs(os.path.dirname(lay))
            with open(lay, "wb") as f:
                f.write(b"x")
            d = md._mirror_dir(lay)
            os.makedirs(d)
            os.replace(p, os.path.join(d, mapdata.PACK_FILE))
            with open(os.path.join(d, "ok"), "w") as f:
                f.write(md._stamp(lay) + "\n" + mapdata.PACK_MARK + "\n" + json.dumps(hdr) + "\n")
            self.assertIsNone(md._mirror_load(lay))


if __name__ == "__main__":
    unittest.main()
