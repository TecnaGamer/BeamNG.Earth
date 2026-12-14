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
            real = md._mirror_prune
            md._mirror_prune = lambda: (called.append(1), real())
            # (a pool worker's process, as multiprocessing names it: the old MainProcess-only exclusion read
            # multiprocessing.current_process() at call time, so restoring it fails this test)
            worker = mock.Mock()
            worker.name = "ForkPoolWorker-3"

            with mock.patch.object(mapdata.MapData, "_mirror_written", mapdata.MIRROR_MB * 1e6), \
                    mock.patch.object(mapdata.MapData, "_mirror_pruned", -1e9), \
                    mock.patch.object(mapdata.MapData, "_mirror_wait", mapdata.MIRROR_PRUNE_S, create=True), \
                    mock.patch("multiprocessing.current_process", return_value=worker):
                with mock.patch("threading.Thread") as th_cls:
                    th_cls.return_value.start.side_effect = lambda: th_cls.call_args[1]["target"]()
                    md._mirror_note(1024)
                    self.assertEqual(len(called), 1)
                    self.assertTrue((Path(td) / "mapdata-mirror" / ".pruned").exists())

                    # Immediate second trigger from another worker respects the shared .pruned stamp.
                    mapdata.MapData._mirror_written = mapdata.MIRROR_MB * 1e6
                    mapdata.MapData._mirror_pruned = -1e9
                    mapdata.MapData._mirror_wait = mapdata.MIRROR_PRUNE_S
                    md._mirror_note(1024)
                    self.assertEqual(len(called), 1)

    def test_unpack_uses_open_read_and_held_large_view_survives_unlink(self):
        import numpy as np
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, mapdata.PACK_FILE)
            small = np.arange(16, dtype=np.int32)
            big = np.arange(100000, dtype=np.int32)  # over MIRROR_SMALL: stays a mapped view
            hdr, _ = mapdata._pack(p, {"a": small, "big": big})
            with mock.patch.object(mapdata.revisitpack, "_open_read", wraps=mapdata.revisitpack._open_read) as m_open:
                view = mapdata._unpack(p, hdr)
            self.assertEqual(m_open.call_count, 1)
            self.assertTrue(view["a"].flags.writeable)  # the small one is a copy
            self.assertFalse(view["big"].flags.writeable)  # the big one is the mapping
            os.remove(p)
            self.assertFalse(os.path.exists(p))
            np.testing.assert_array_equal(view["big"], big)
            np.testing.assert_array_equal(view["a"], small)

    @unittest.skipUnless(os.name == "nt", "delete-while-mapped is a Windows question (F6)")
    def test_windows_delete_while_mapped(self):
        import numpy as np
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, mapdata.PACK_FILE)
            big = np.arange(100000, dtype=np.int32)
            hdr, _ = mapdata._pack(p, {"big": big})
            view = mapdata._unpack(p, hdr)
            os.remove(p)  # must not raise PermissionError with the view kept
            np.testing.assert_array_equal(view["big"], big)
            del view

    def _entry(self, d, nbytes, mt, ok=True, name=None):
        d.mkdir(parents=True)
        (d / (name or mapdata.PACK_FILE)).write_bytes(b"x" * nbytes)
        if ok:
            (d / "ok").write_text("1", encoding="ascii")
            os.utime(d / "ok", (mt, mt))

    def test_tmp_folder_is_neither_counted_nor_touched(self):
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                self._entry(mroot / "a", 60000, 1000.0)
                self._entry(mroot / "b.1.2.tmp", 90000, 1.0)  # a writer's work in progress, even with its ok
                self.assertEqual(mapdata.prune_mirror(td), 0)  # 60 KB of 100 KB counted
                self.assertTrue((mroot / "b.1.2.tmp" / "ok").exists())
                self._entry(mroot / "c", 60000, 2000.0)
                self.assertEqual(mapdata.prune_mirror(td), 1)  # now 120 KB: the oldest goes
                self.assertFalse((mroot / "a").exists())
                self.assertTrue((mroot / "b.1.2.tmp" / "pack.bin").exists())

    def test_dec_orphan_is_swept_first(self):
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                self._entry(mroot / "old", 40000, 1000.0)
                self._entry(mroot / "dec", 70000, 0, ok=False, name="roads.zst")
                self.assertEqual(mapdata.prune_mirror(td), 1)
                self.assertFalse((mroot / "dec").exists())
                self.assertTrue((mroot / "old").exists())

    def test_future_stamp_does_not_block_runtime_prune(self):
        import time
        with tempfile.TemporaryDirectory() as td:
            mark = Path(td) / "mapdata-mirror" / ".pruned"
            mark.parent.mkdir(parents=True)
            mark.write_bytes(b"")
            os.utime(mark, (time.time() + 86400, time.time() + 86400))
            md = object.__new__(mapdata.MapData)
            md.cache_dir = td
            called = []
            real = md._mirror_prune
            md._mirror_prune = lambda: (called.append(1), real())     # (a walk that finishes)
            with mock.patch.object(mapdata.MapData, "_mirror_written", mapdata.MIRROR_MB * 1e6), \
                    mock.patch.object(mapdata.MapData, "_mirror_pruned", -1e9), \
                    mock.patch.object(mapdata.MapData, "_mirror_wait", mapdata.MIRROR_PRUNE_S, create=True), \
                    mock.patch("threading.Thread") as th_cls:
                th_cls.return_value.start.side_effect = lambda: th_cls.call_args[1]["target"]()
                md._mirror_note(1024)
            self.assertEqual(called, [1])
            self.assertLessEqual(os.path.getmtime(mark), time.time() + 5)  # re-stamped with now

    def test_prune_mirror_touches_the_stamp(self):
        with tempfile.TemporaryDirectory() as td:
            mapdata.prune_mirror(td)
            self.assertTrue((Path(td) / "mapdata-mirror" / ".pruned").exists())

    def test_eviction_never_enters_a_subfolder(self):
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            outside = Path(td) / "outside"
            outside.mkdir()
            (outside / "keep.bin").write_bytes(b"k")
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(mroot / "a", 60000, 1000.0)
                try:
                    os.symlink(outside, mroot / "a" / "j", target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest("no symlinks")
                mapdata.prune_mirror(td)
            self.assertTrue((outside / "keep.bin").exists())

    def _note_env(self, td, called, prune=None):
        """A MapData on cache td whose prune thread runs inline (prune: its walk, default a stand-in that records
        only), with the class's mirror counters patched fresh."""
        import contextlib
        md = object.__new__(mapdata.MapData)
        md.cache_dir = td
        md._mirror_prune = lambda: (called.append(1), prune and prune())
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(mapdata.MapData, "_mirror_written", mapdata.MIRROR_MB * 1e6))
        stack.enter_context(mock.patch.object(mapdata.MapData, "_mirror_pruned", -1e9))
        stack.enter_context(mock.patch.object(mapdata.MapData, "_mirror_wait", mapdata.MIRROR_PRUNE_S, create=True))
        th_cls = stack.enter_context(mock.patch("threading.Thread"))
        th_cls.return_value.start.side_effect = lambda: th_cls.call_args[1]["target"]()
        return md, stack

    def test_suppressed_prune_keeps_the_write_credit(self):
        # (Codex r1 P2 on our take of #1660: each process reset its count before the shared stamp's check, so a
        # suppressed walk threw the credit away and none reached the threshold again: 2.55 GB kept.)
        import time
        with tempfile.TemporaryDirectory() as td:
            mark = Path(td) / "mapdata-mirror" / ".pruned"
            mark.parent.mkdir(parents=True)
            mark.write_bytes(b"")                                   # fresh: another process walked just now
            called, clock, stats = [], [1000.0], []
            md, stack = self._note_env(td, called)
            real_getmtime = os.path.getmtime

            def getmtime(p):
                if os.path.basename(p) in (".pruned", ".pruning"):
                    stats.append(p)
                return real_getmtime(p)
            thr = mapdata.MIRROR_MB * 1e6 / 8
            with stack, mock.patch.object(mapdata.time, "monotonic", side_effect=lambda: clock[0]), \
                    mock.patch("os.path.getmtime", side_effect=getmtime):
                mapdata.MapData._mirror_written = thr
                md._mirror_note(1)
                self.assertEqual(called, [])
                self.assertGreaterEqual(mapdata.MapData._mirror_written, thr, "the credit kept")
                n = len(stats)
                self.assertGreater(n, 0)
                clock[0] += 10.0
                md._mirror_note(1)                                  # the stamp still fresh: not even looked at
                self.assertEqual((called, len(stats)), ([], n))
                old = time.time() - 2 * mapdata.MIRROR_PRUNE_S
                os.utime(mark, (old, old))
                clock[0] += mapdata.MIRROR_PRUNE_S
                md._mirror_note(1)                                  # the stamp aged out: the kept credit walks
                self.assertEqual(called, [1])
                self.assertLess(mapdata.MapData._mirror_written, thr)

    def test_killed_walk_leaves_no_completion_stamp_and_its_claim_expires(self):
        # (Codex r1 P2 on our take of #1660: the stamp was touched before the walk, so a pool worker that exited
        # before its daemon thread's walk held every other process off with nothing pruned.)
        import time
        lease_s = getattr(mapdata, "MIRROR_LEASE_S", 300.0)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "mapdata-mirror"
            called = []
            md, stack = self._note_env(td, called)              # the worker exits before its walk: nothing walked
            with stack:
                md._mirror_note(1)
                self.assertEqual(called, [1])
                self.assertFalse((root / ".pruned").exists(), "no completion stamp without a finished walk")
                self.assertTrue((root / ".pruning").exists(), "the walk claimed")
                mapdata.MapData._mirror_written = mapdata.MIRROR_MB * 1e6   # another process, within the lease
                mapdata.MapData._mirror_pruned = -1e9
                mapdata.MapData._mirror_wait = mapdata.MIRROR_PRUNE_S
                md._mirror_note(1)
                self.assertEqual(called, [1])
                old = time.time() - lease_s - 1                 # the dead worker's claim expired: taken over
                os.utime(root / ".pruning", (old, old))
                mapdata.MapData._mirror_pruned = -1e9
                mapdata.MapData._mirror_wait = mapdata.MIRROR_PRUNE_S
                md._mirror_note(1)
                self.assertEqual(called, [1, 1])

    def test_finished_walk_stamps_and_releases(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                self._entry(root / "a", 60000, 1000.0)
                self._entry(root / "b", 60000, 2000.0)
                (root / ".pruning").write_bytes(b"")            # a fresh claim: earthd's start prune walks anyway
                self.assertEqual(mapdata.prune_mirror(td), 1)
            self.assertTrue((root / ".pruned").exists())
            self.assertFalse((root / ".pruning").exists())
            # a runtime walk that finishes leaves the same: stamped, released
            called = []
            md, stack = self._note_env(td, called, prune=lambda: mapdata.prune_mirror(td))
            os.remove(root / ".pruned")
            with stack:
                md._mirror_note(1)
            self.assertEqual(called, [1])
            self.assertTrue((root / ".pruned").exists())
            self.assertFalse((root / ".pruning").exists())

    def test_orphan_republished_during_eviction_is_whole_or_missed(self):
        # (Codex r1 P2 on our take of #1660: the eviction's listing of an orphan (roads.zst, no ok) goes stale when a
        # writer publishes a complete entry in its place; the new roads.zst was removed and the new ok kept, so
        # roadlayercache.has() said yes and load() missed for good. The publish here lands just before the payload's
        # unlink, after any first unlink of ok.)
        import shutil
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            dec = mroot / "dec"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                self._entry(mroot / "old", 40000, 1000.0)
                self._entry(dec, 70000, 0, ok=False, name="roads.zst")
                for f in dec.iterdir():
                    os.utime(f, (1000.0, 1000.0))
                real_remove = os.remove
                published = []

                def remove(p, *a, **kw):
                    if Path(p) == dec / "roads.zst" and not published:
                        published.append(1)
                        tmp = mroot / "dec.9.9.tmp"          # a writer: its tmp folder renamed into place
                        tmp.mkdir()
                        (tmp / "roads.zst").write_bytes(b"z" * 100)
                        (tmp / "ok").write_text("key\n{}", encoding="ascii")
                        shutil.rmtree(dec)
                        os.rename(tmp, dec)
                    return real_remove(p, *a, **kw)

                with mock.patch("os.remove", side_effect=remove):
                    mapdata.prune_mirror(td)
            self.assertEqual(published, [1])
            self.assertTrue((dec / "roads.zst").exists() or not (dec / "ok").exists(),
                            "never an ok without its payload")

    def _outside(self, td):
        """A folder outside the mirror that looks like an orphaned entry (payload, no 'ok')."""
        outside = Path(td) / "outside"
        outside.mkdir()
        (outside / "survey.npy").write_bytes(b"s" * 50000)
        (outside / "notes.txt").write_bytes(b"n")
        return outside

    def test_walk_never_enters_a_junction(self):
        # (Codex r1 P1 on our take of #1660: os.walk descends a Windows junction, islink False; its target looked
        # like an orphan and was deleted. On Linux a real folder stands in, named a junction by the link predicate.)
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(mroot / "14" / "1" / "a", 60000, 1000.0)
                j = mroot / "14" / "j"
                j.mkdir(parents=True)
                (j / "survey.npy").write_bytes(b"s" * 50000)
                (j / "notes.txt").write_bytes(b"n")
                real = getattr(mapdata, "_is_link", lambda p, st=None: False)
                with mock.patch.object(mapdata, "_is_link", create=True,
                                       side_effect=lambda p, st=None: Path(p) == j or real(p, st)):
                    mapdata.prune_mirror(td)
            self.assertTrue((j / "survey.npy").exists())
            self.assertTrue((j / "notes.txt").exists())
            self.assertFalse((mroot / "14" / "1" / "a").exists())    # the real entry still pruned

    def test_walk_never_enters_a_symlinked_folder(self):
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            outside = self._outside(td)
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(mroot / "14" / "1" / "a", 60000, 1000.0)
                try:
                    os.symlink(outside, mroot / "14" / "s", target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest("no symlinks")
                mapdata.prune_mirror(td)
            self.assertTrue((outside / "survey.npy").exists())
            self.assertTrue((outside / "notes.txt").exists())

    def test_linked_mirror_root_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            outside = self._outside(td)
            try:
                os.symlink(outside, Path(td) / "mapdata-mirror", target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("no symlinks")
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self.assertEqual(mapdata.prune_mirror(td), 0)
            self.assertEqual(sorted(os.listdir(outside)), ["notes.txt", "survey.npy"])   # nothing written either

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
