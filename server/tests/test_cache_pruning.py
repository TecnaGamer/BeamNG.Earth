"""Tests for the mapdata-mirror's pruning: Windows delete sharing, ok-last eviction, the walk's lease, worker pruning."""
import contextlib
import errno
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import mapdata  # noqa: E402
import roadlayercache  # noqa: E402


def _target(p, dir_fd=None):
    """The path an unlink acts on: (name, dir_fd) resolved through /proc (Linux), else the path made absolute."""
    p = os.fspath(p)
    if dir_fd is not None:
        return os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), p)
    return os.path.abspath(p)


@contextlib.contextmanager
def _unlink_hook(fn):
    """os.unlink and os.remove (each eviction path's call) both through fn(target path, do): do() is the real call."""
    def make(real):
        def call(p, *a, **kw):
            return fn(_target(p, kw.get("dir_fd")), lambda: real(p, *a, **kw))
        return call
    with mock.patch("os.unlink", side_effect=make(os.unlink)), mock.patch("os.remove", side_effect=make(os.remove)):
        yield


def _locked(*paths):
    """An unlink hook: the given files cannot be deleted (a Windows mapping held them)."""
    paths = {os.fspath(p) for p in paths}

    def fn(t, do):
        if t in paths:
            raise PermissionError(errno.EACCES, "simulated Windows mapping", t)
        return do()
    return _unlink_hook(fn)


@contextlib.contextmanager
def _after_walk(hook):
    """hook() once between the prune's walk and its first eviction (the parent commit's prune: before its eviction's
    first listing)."""
    if hasattr(mapdata, "_walk_mirror"):
        real = mapdata._walk_mirror

        def walk(*a, **kw):
            got = real(*a, **kw)
            hook()
            return got
        with mock.patch.object(mapdata, "_walk_mirror", side_effect=walk):
            yield
    else:
        real, done = os.listdir, []

        def listdir(p="."):
            if not done:
                done.append(1)
                hook()
            return real(p)
        with mock.patch("os.listdir", side_effect=listdir):
            yield


def _paths():
    """[(name, context)]: the eviction through descriptors where the OS has them, and the path fallback (Windows')."""
    out = [("path", mock.patch.object(mapdata, "_DIR_FD", False, create=True))]
    if getattr(mapdata, "_DIR_FD", False):
        out.insert(0, ("fd", contextlib.nullcontext()))
    return out


def _claim(root, force=False):
    """_mirror_claim's (wait, token) (the parent commit's returned the wait alone)."""
    got = mapdata._mirror_claim(str(root), force)
    return got if isinstance(got, tuple) else (got, None)


PACK_OK = "0 0\n" + mapdata.PACK_MARK + "\n[]\n"


class MirrorPruneFixTest(unittest.TestCase):
    def test_locked_payload_keeps_its_ok_and_stays_counted(self):
        # (spec test 1 of tq1660-design.md: ok-last. A pack.bin Windows will not delete keeps its 'ok', so the entry is
        # still counted and retried; the old order (ok first) left a folder no walk counted again.)
        for how, ctx in _paths():
            with self.subTest(how), ctx, tempfile.TemporaryDirectory() as td:
                td = os.path.realpath(td)
                mroot = Path(td) / "mapdata-mirror"
                with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                    dirs = []
                    for idx in range(3):
                        self._entry(mroot / f"entry_{idx}", 60000, 1000.0 + idx * 10.0)
                        dirs.append(mroot / f"entry_{idx}")
                    with _locked(dirs[0] / mapdata.PACK_FILE):
                        removed = mapdata.prune_mirror(td)
                    self.assertTrue((dirs[0] / "ok").exists(), "the locked entry keeps its marker")
                    self.assertTrue((dirs[0] / mapdata.PACK_FILE).exists())
                    self.assertEqual(removed, 2)            # freed counts only the unlinked: the next two go
                    self.assertFalse(dirs[1].exists())
                    self.assertFalse(dirs[2].exists())
                    # still counted at its full size: 60 KB of 100 KB, nothing to do
                    self.assertEqual(mapdata.prune_mirror(td), 0)
                    self.assertTrue((dirs[0] / mapdata.PACK_FILE).exists())
                    # unlocked, and over the cap again: the oldest goes now
                    self._entry(mroot / "entry_3", 60000, 2000.0)
                    self.assertEqual(mapdata.prune_mirror(td), 1)
                    self.assertFalse(dirs[0].exists())
                    self.assertTrue((mroot / "entry_3").exists())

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

    def _entry(self, d, nbytes, mt, ok=True, name=None, okbody="1"):
        d.mkdir(parents=True)
        (d / (name or mapdata.PACK_FILE)).write_bytes(b"x" * nbytes)
        if ok:
            (d / "ok").write_text(okbody, encoding="ascii")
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
            real_lstat = os.lstat                                 # the stamps' ages are read by lstat (Codex r2 P3)

            def lstat(p, *a, **k):
                if os.path.basename(os.fspath(p)) in (".pruned", ".pruning"):
                    stats.append(p)
                return real_lstat(p, *a, **k)
            thr = mapdata.MIRROR_MB * 1e6 / 8
            with stack, mock.patch.object(mapdata.time, "monotonic", side_effect=lambda: clock[0]), \
                    mock.patch("os.lstat", side_effect=lstat):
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

    def _republish(self, d, body=b"N" * 100):
        """A writer's publish of d: its old folder cleared, its tmp folder (a new pack and 'ok') renamed into place."""
        tmp = Path(str(d) + ".9.9.tmp")
        tmp.mkdir()
        (tmp / mapdata.PACK_FILE).write_bytes(body)
        (tmp / "ok").write_text("new\n" + mapdata.PACK_MARK + "\n[]\n", encoding="ascii")
        shutil.rmtree(d)
        os.rename(tmp, d)

    def _whole_or_missed(self, d, how):
        ok, pack = (d / "ok").exists(), (d / mapdata.PACK_FILE).exists()
        self.assertFalse(pack and not ok, f"{how}: a payload without its ok is never counted again")
        if ok and pack:
            self.assertEqual((d / mapdata.PACK_FILE).read_bytes(), b"N" * 100, how)
            self.assertTrue((d / "ok").read_text().startswith("new"), how)
        return ok and pack

    def test_entry_republished_at_the_first_unlink(self):
        # (spec test 3; Codex r1/r2 P2 on our take of #1660: the eviction's stale listing went on into the new entry.
        # Through descriptors the old folder's own names go and the new entry stays whole; on the path fallback it
        # ends whole, missing, or an ok without payload that has() and the readers refuse.)
        for how, ctx in _paths():
            with self.subTest(how), ctx, tempfile.TemporaryDirectory() as td:
                td = os.path.realpath(td)
                mroot = Path(td) / "mapdata-mirror"
                e = mroot / "e"
                with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                    self._entry(e, 70000, 1000.0, okbody=PACK_OK)
                    self._entry(mroot / "new", 40000, 2000.0, okbody=PACK_OK)
                    published = []

                    def fn(t, do):
                        if os.path.dirname(t) == str(e) and not published:
                            published.append(1)
                            self._republish(e)
                        return do()
                    with _unlink_hook(fn):
                        mapdata.prune_mirror(td)
                self.assertEqual(published, [1])
                whole = self._whole_or_missed(e, how)
                if how == "fd":
                    self.assertTrue(whole, "the descriptor's unlinks reach only the old folder")

    def test_entry_republished_at_the_last_step(self):
        # (tq1660 design review R1: on the path fallback a writer publishing after the payload's unlink and before the
        # ok's lost its new ok to the pruner's last unlink: a payload with no marker, the original bug.)
        for how, ctx in _paths():
            with self.subTest(how), ctx, tempfile.TemporaryDirectory() as td:
                td = os.path.realpath(td)
                mroot = Path(td) / "mapdata-mirror"
                e = mroot / "e"
                with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                    self._entry(e, 70000, 1000.0, okbody=PACK_OK)
                    self._entry(mroot / "new", 40000, 2000.0, okbody=PACK_OK)
                    published = []

                    def fn(t, do):
                        got = do()
                        if t == str(e / mapdata.PACK_FILE) and not published:
                            published.append(1)
                            self._republish(e)
                        return got
                    with _unlink_hook(fn):
                        mapdata.prune_mirror(td)
                self.assertEqual(published, [1])
                self.assertTrue(self._whole_or_missed(e, how), f"{how}: the new entry is whole")

    def test_interrupted_eviction_keeps_ok_and_has_refuses_it(self):
        # (spec test 2; Codex r2 P2: a worker rotated out between the payload's unlink and the ok's left an ok whose
        # roads.zst was gone, and roadlayercache.has() said yes, so the layer was never written again.)
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = Path(td) / "mapdata-mirror"
            dec = mroot / "c.dec"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(dec, 60000, 1000.0, name=roadlayercache.BLOB, okbody="key\n{}")

                def fn(t, do):
                    got = do()
                    if t == str(dec / roadlayercache.BLOB):
                        raise SystemExit("rotated out")
                    return got
                with _unlink_hook(fn), self.assertRaises(SystemExit):
                    mapdata.prune_mirror(td)
                self.assertTrue((dec / "ok").exists(), "ok is the last to go")
                self.assertFalse((dec / roadlayercache.BLOB).exists())
                self.assertFalse(roadlayercache.has(str(dec), "key"), "an ok without roads.zst is no layer")
                self.assertFalse((mroot / ".pruning").exists(), "the lease released")
                self._entry(mroot / "z", 60000, 2000.0)
                mapdata.prune_mirror(td)                    # counted, and the oldest: removed
                self.assertFalse(dec.exists())

    def test_foreign_file_is_neither_counted_nor_removed(self):
        # (spec test 5: only the mirror's own names are unlinked; a folder keeps what it holds of anything else)
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                self._entry(mroot / "a", 60000, 1000.0, okbody=PACK_OK)
                (mroot / "a" / "notes.txt").write_bytes(b"n" * 500000)
                self._entry(mroot / "b", 30000, 2000.0, okbody=PACK_OK)
                self.assertEqual(mapdata.prune_mirror(td), 0)       # 90 KB counted, not 590
                self.assertTrue((mroot / "a" / mapdata.PACK_FILE).exists())
                self._entry(mroot / "c", 30000, 3000.0, okbody=PACK_OK)
                mapdata.prune_mirror(td)
            self.assertFalse((mroot / "a" / mapdata.PACK_FILE).exists())
            self.assertFalse((mroot / "a" / "ok").exists())
            self.assertTrue((mroot / "a" / "notes.txt").exists())
            self.assertTrue((mroot / "b").exists() and (mroot / "c").exists())

    def test_npy_unlinked_only_in_a_legacy_entry(self):
        # (design review: *.npy is a broad class; a pack entry's eviction touches pack.bin and ok alone)
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(mroot / "pack", 60000, 1000.0, okbody=PACK_OK)
                (mroot / "pack" / "stray.npy").write_bytes(b"s")
                self._entry(mroot / "legacy", 60000, 1000.0, name="lonlat.npy", okbody="0 0\nlonlat\n")
                mapdata.prune_mirror(td)
            self.assertTrue((mroot / "pack" / "stray.npy").exists())
            self.assertFalse((mroot / "pack" / mapdata.PACK_FILE).exists())
            self.assertFalse((mroot / "legacy").exists())

    def test_entry_read_or_republished_after_the_walk_is_skipped(self):
        # (design review: the walk's oldest may be read (its ok's mtime bumped) or published again before its
        # eviction; it is no longer the oldest and stays, the next one goes)
        for how, ctx in _paths():
            with self.subTest(how), ctx, tempfile.TemporaryDirectory() as td:
                td = os.path.realpath(td)
                mroot = Path(td) / "mapdata-mirror"
                with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                    self._entry(mroot / "a", 60000, 1000.0, okbody=PACK_OK)
                    self._entry(mroot / "b", 60000, 2000.0, okbody=PACK_OK)
                    with _after_walk(lambda: os.utime(mroot / "a" / "ok")):     # read now
                        mapdata.prune_mirror(td)
                self.assertTrue((mroot / "a" / mapdata.PACK_FILE).exists(), how)
                self.assertFalse((mroot / "b").exists(), how)

    def _swap_for_link(self, d, target):
        shutil.rmtree(d)
        os.symlink(target, d, target_is_directory=True)

    def test_folder_swapped_for_a_link_after_the_walk_is_not_followed(self):
        # (spec test 4; Codex r2 P1: the walk's link check came before the eviction, which resolved the saved path
        # again: an entry or a parent folder swapped for a link meanwhile sent the deletes outside the mirror)
        for where in ("entry", "parent"):
            for how, ctx in _paths():
                with self.subTest(where=where, how=how), ctx, tempfile.TemporaryDirectory() as td:
                    td = os.path.realpath(td)
                    mroot = Path(td) / "mapdata-mirror"
                    out = Path(td) / "outside"
                    ext = out / "a" if where == "parent" else out
                    ext.mkdir(parents=True)
                    (ext / mapdata.PACK_FILE).write_bytes(b"p" * 100)
                    (ext / "notes.txt").write_bytes(b"n")
                    (ext / "ok").write_text(PACK_OK, encoding="ascii")
                    with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                        self._entry(mroot / "14" / "1" / "a", 60000, 1000.0, okbody=PACK_OK)
                        os.utime(ext / "ok", ns=(os.lstat(mroot / "14" / "1" / "a" / "ok").st_mtime_ns,) * 2)
                        swapped = mroot / "14" / "1" / "a" if where == "entry" else mroot / "14" / "1"
                        try:
                            os.symlink(out, Path(td) / "probe", target_is_directory=True)
                        except (OSError, NotImplementedError):
                            self.skipTest("no symlinks")
                        with _after_walk(lambda: self._swap_for_link(swapped, out)):
                            mapdata.prune_mirror(td)
                    self.assertEqual(sorted(os.listdir(ext)), ["notes.txt", "ok", mapdata.PACK_FILE])

    def test_path_fallback_rechecks_before_each_unlink(self):
        # (spec test 4, the fallback's residual: the folder passed its first check, then turned into a link; each
        # unlink checks again, and only the mirror's own names are ever unlinked)
        if not hasattr(mapdata, "_plain"):
            self.fail("no per-unlink recheck (_plain)")
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = Path(td) / "mapdata-mirror"
            out = Path(td) / "outside"
            out.mkdir()
            (out / mapdata.PACK_FILE).write_bytes(b"p" * 100)
            (out / "notes.txt").write_bytes(b"n")
            (out / "ok").write_text(PACK_OK, encoding="ascii")
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01), mock.patch.object(mapdata, "_DIR_FD", False):
                self._entry(mroot / "a", 60000, 1000.0, okbody=PACK_OK)
                os.utime(out / "ok", ns=(os.lstat(mroot / "a" / "ok").st_mtime_ns,) * 2)
                try:
                    self._swap_for_link(mroot / "a", out)
                except (OSError, NotImplementedError):
                    self.skipTest("no symlinks")
                real, n = mapdata._plain, []

                def once(*a, **kw):                 # (the first check fooled, the later ones not)
                    n.append(1)
                    return True if len(n) == 1 else real(*a, **kw)
                with mock.patch.object(mapdata, "_plain", side_effect=once), \
                        mock.patch.object(mapdata, "_walk_mirror",
                                          return_value=([(os.lstat(out / "ok").st_mtime_ns, 70000, ("a",))],
                                                        70000, False)):
                    mapdata.prune_mirror(td)
            self.assertEqual(sorted(os.listdir(out)), ["notes.txt", "ok", mapdata.PACK_FILE])

    def test_cap_guard_when_locked_bytes_exceed_the_target(self):
        # (design review: locked entries over the target made every prune evict every unlocked entry, the newest too)
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.20):
                lock = []
                for i, n in enumerate("abc"):
                    self._entry(mroot / n, 59000, 1000.0 + i, okbody=PACK_OK)
                    lock.append(mroot / n / mapdata.PACK_FILE)
                for i, n in enumerate("defgh"):
                    self._entry(mroot / n, 10000, 2000.0 + i, okbody=PACK_OK)
                with _locked(*lock):
                    mapdata.prune_mirror(td)            # 227 KB: locked 177 KB > the 160 KB target: stop at 200
            self.assertEqual([n for n in "abcdefgh" if (mroot / n).exists()], list("abcgh"))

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


class MirrorLeaseTest(unittest.TestCase):
    """The walk's lease (mapdata-mirror/.pruning: O_EXCL, a heartbeat, MIRROR_LEASE_S) and completion stamp (.pruned)."""

    def _root(self, td):
        root = Path(td) / "mapdata-mirror"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def test_fresh_lease_loses_without_touching_it(self):
        # (spec test 6a; Codex r2 P2: a second claimant whose O_EXCL create failed refreshed the first's brand-new
        # lease and walked too)
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            lease = root / ".pruning"
            real_open = os.open

            def racing_open(p, flags, *a, **kw):        # (another process creates it between held() and ours)
                if os.path.basename(os.fspath(p)) == ".pruning" and flags & os.O_EXCL and not lease.exists():
                    lease.write_text("other", encoding="ascii")
                    os.utime(lease, (time.time() - 5, time.time() - 5))
                return real_open(p, flags, *a, **kw)
            with mock.patch("os.open", side_effect=racing_open):
                wait, _ = _claim(root)
            self.assertGreater(wait, 0, "the second claimant loses")
            self.assertLess(time.time() - os.lstat(lease).st_mtime, mapdata.MIRROR_LEASE_S)
            self.assertGreater(time.time() - os.lstat(lease).st_mtime, 4, "the other's lease not touched")
            self.assertEqual(lease.read_text(), "other")

    def _stale(self, root):
        lease = root / ".pruning"
        lease.write_text("dead", encoding="ascii")
        old = time.time() - mapdata.MIRROR_LEASE_S - 10
        os.utime(lease, (old, old))
        return lease

    def _rename_hook(self, before):
        """os.rename with before() run once ahead of the first rename of the lease."""
        real, done = os.rename, []

        def rename(a, b, *x, **kw):
            if os.path.basename(os.fspath(a)) == ".pruning" and not done:
                done.append(1)
                before()
            return real(a, b, *x, **kw)
        return mock.patch("os.rename", side_effect=rename)

    def test_stale_lease_two_claimants_winner_first(self):
        # (spec test 6b, design review: A took the stale lease over and made a fresh one; B, which saw the stale one,
        # then renamed A's fresh lease away and won too. B finds its renamed file fresh, puts it back and loses.)
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            lease = self._stale(root)

            def a_takes_over():
                os.remove(lease)
                lease.write_text("A", encoding="ascii")
            with self._rename_hook(a_takes_over):
                wait, _ = _claim(root)
            self.assertGreater(wait, 0, "B loses")
            self.assertEqual(lease.read_text(), "A", "A's lease back in place")
            self.assertEqual([n for n in os.listdir(root) if n.endswith(".stale")], [])

    def test_stale_lease_two_claimants_rename_first(self):
        # (spec test 6b, the other order: A's rename of the stale lease comes before B's)
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            lease = self._stale(root)
            with self._rename_hook(lambda: os.rename(lease, root / ".pruning.A.stale")):
                wait, _ = _claim(root)
            self.assertGreater(wait, 0, "B loses")
            self.assertFalse(lease.exists())

    def test_heartbeat_keeps_a_long_walk_leased(self):
        # (spec test 6c; Codex r2 P2: a 30 s lease with no heartbeat expires under a long walk. The heartbeat is an
        # explicit utime: NTFS updates an open handle's write time lazily.)
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            wait, token = _claim(root)
            self.assertEqual(wait, 0)
            lease = root / ".pruning"
            clock = [100.0]
            with mock.patch.object(mapdata.time, "monotonic", side_effect=lambda: clock[0]):
                beat = mapdata._Lease(str(root), token)
                for _ in range(20):                         # a 42 s walk
                    old = time.time() - mapdata.MIRROR_LEASE_S + 3
                    os.utime(lease, (old, old))
                    clock[0] += mapdata._HEARTBEAT_S + 0.1
                    beat.beat()
                    self.assertLess(time.time() - os.lstat(lease).st_mtime, 3)
                    self.assertGreater(_claim(root)[0], 0, "held off all along")
            self.assertTrue(beat.release())
            self.assertFalse(lease.exists())

    def test_release_spares_a_lease_taken_over(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            wait, token = _claim(root)
            (root / ".pruning").write_text("another", encoding="ascii")
            self.assertFalse(mapdata._Lease(str(root), token).release())
            self.assertEqual((root / ".pruning").read_text(), "another")

    def test_linked_stamp_files_are_never_followed(self):
        # (spec test 10; Codex r2 P3: the stamp's open("ab") and utime followed a link out of the mirror)
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            ext = []
            for name in (".pruned", ".pruning"):
                f = Path(td) / ("ext" + name)
                f.write_text("keep", encoding="ascii")
                os.utime(f, (1000.0, 1000.0))
                try:
                    os.symlink(f, root / name)
                except (OSError, NotImplementedError):
                    self.skipTest("no symlinks")
                ext.append(f)
            mapdata.prune_mirror(td)
            for f in ext:
                self.assertEqual((f.read_text(), os.stat(f).st_mtime), ("keep", 1000.0))
            self.assertFalse(os.path.islink(root / ".pruned"), "the stamp replaced the link itself")


class MirrorWalkErrorTest(unittest.TestCase):
    """Which walk errors keep the completion stamp off (design review R2)."""

    def _tree(self, td):
        mroot = Path(td) / "mapdata-mirror"
        for i, n in enumerate(("a", "b", "c")):
            d = mroot / "14" / n
            d.mkdir(parents=True)
            (d / mapdata.PACK_FILE).write_bytes(b"x" * 60000)
            (d / "ok").write_text(PACK_OK, encoding="ascii")
            os.utime(d / "ok", (1000.0 + i, 1000.0 + i))
        return mroot

    def _prune_with(self, td, bad, err):
        real = os.scandir

        def scandir(p="."):
            if os.path.abspath(os.fspath(p)) == os.fspath(bad):
                raise OSError(err, os.strerror(err), os.fspath(p))
            return real(p)
        with mock.patch.object(mapdata, "MIRROR_MB", 0.10), mock.patch("os.scandir", side_effect=scandir):
            return mapdata.prune_mirror(td)

    def test_root_emfile_leaves_no_stamp(self):
        # (spec test 7; Codex r2 P2: os.walk ignored a failed root scandir, found nothing and stamped a finished walk)
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = self._tree(td)
            self.assertEqual(self._prune_with(td, mroot, errno.EMFILE), 0)
            self.assertFalse((mroot / ".pruned").exists())
            self.assertFalse((mroot / ".pruning").exists(), "the lease released")

    def test_subfolder_emfile_leaves_no_stamp_but_evicts_what_was_found(self):
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = self._tree(td)
            self._prune_with(td, mroot / "14" / "b", errno.EMFILE)
            self.assertFalse((mroot / ".pruned").exists())
            self.assertFalse((mroot / ".pruning").exists())
            self.assertFalse((mroot / "14" / "a").exists(), "120 KB found: the oldest evicted")
            self.assertTrue((mroot / "14" / "b" / "ok").exists())

    def test_enoent_mid_walk_still_stamps(self):
        # (design review R2: a writer's rename under the walk is the normal case on a first visit; it must not
        # remove the 120 s throttle)
        for err in (errno.ENOENT, errno.ENOTDIR):
            with self.subTest(errno.errorcode[err]), tempfile.TemporaryDirectory() as td:
                td = os.path.realpath(td)
                mroot = self._tree(td)
                self._prune_with(td, mroot / "14" / "b", err)
                self.assertTrue((mroot / ".pruned").exists())

    def test_persistent_eacces_folder_still_stamps(self):
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            mroot = self._tree(td)
            self._prune_with(td, mroot / "14" / "b", errno.EACCES)
            self.assertTrue((mroot / ".pruned").exists())
            self.assertFalse((mroot / "14" / "a").exists())



def _note_now(md):
    """md's next _mirror_note walks (a process's first write: the class's counters as a new process has them)."""
    mapdata.MapData._mirror_written = mapdata.MIRROR_MB * 1e6
    mapdata.MapData._mirror_pruned = -1e9
    mapdata.MapData._mirror_wait = mapdata.MIRROR_PRUNE_S


def _child_walk(td, slow, grace):
    """A pool worker's last job: a write that triggers a prune, then the process's normal end (its walk on a
    thread, each folder's listing slowed down)."""
    mapdata._EXIT_GRACE_S = grace
    real = os.scandir

    def scandir(p="."):
        time.sleep(slow)
        return real(p)
    os.scandir = scandir
    md = object.__new__(mapdata.MapData)
    md.cache_dir = td
    _note_now(md)
    md._mirror_note(1)


class MirrorThreadTest(unittest.TestCase):
    def _layer(self, td):
        md = object.__new__(mapdata.MapData)
        md.cache_dir = td
        lay = os.path.join(td, "mapdata", "1", "2", "3", "dem.npz")
        os.makedirs(os.path.dirname(lay))
        with open(lay, "wb") as f:
            f.write(b"x")
        return md, lay

    def test_thread_start_failure_keeps_the_load_and_the_credit(self):
        # (spec test 8; Codex r2 P2: RuntimeError("can't start new thread") escaped layer_arrays after a good load)
        import numpy as np
        with tempfile.TemporaryDirectory() as td:
            md, lay = self._layer(td)
            arrays = {"provenance": np.array([1], np.int32), "z": np.arange(50000, dtype=np.int32)}
            with mock.patch.object(mapdata.MapData, "_mirror_written", 0.0), \
                    mock.patch.object(mapdata.MapData, "_mirror_pruned", -1e9), \
                    mock.patch.object(mapdata.MapData, "_mirror_wait", mapdata.MIRROR_PRUNE_S, create=True), \
                    mock.patch("threading.Thread") as th_cls:
                th_cls.return_value.start.side_effect = RuntimeError("can't start new thread")
                _note_now(md)
                got = md._mirrored(None, "dem", lay, arrays)
                np.testing.assert_array_equal(got["z"], arrays["z"])
                self.assertGreaterEqual(mapdata.MapData._mirror_written, mapdata.MIRROR_MB * 1e6 / 8, "credit kept")
                self.assertLessEqual(mapdata.MapData._mirror_wait, 1.0, "tried again soon")
            self.assertFalse((Path(td) / "mapdata-mirror" / ".pruning").exists(), "no lease left")

    def _fork(self):
        import multiprocessing
        try:
            return multiprocessing.get_context("fork")
        except ValueError:
            self.skipTest("no fork")

    def _folders(self, td, n):
        for i in range(n):
            d = Path(td) / "mapdata-mirror" / "14" / str(i)
            d.mkdir(parents=True)
            (d / "ok").write_text(PACK_OK, encoding="ascii")

    def test_worker_walk_finishes_before_the_worker_exits(self):
        # (spec test 9; Codex r2 P2: a pool worker rotated out before its daemon thread's walk finished, so each
        # rotation dropped the walk it had claimed. A worker's walk thread is not a daemon: a normal exit joins it.)
        ctx = self._fork()
        with tempfile.TemporaryDirectory() as td:
            self._folders(td, 8)
            p = ctx.Process(target=_child_walk, args=(td, 0.05, 5.0))
            p.start()
            p.join(30)
            self.assertEqual(p.exitcode, 0)
            root = Path(td) / "mapdata-mirror"
            self.assertTrue((root / ".pruned").exists(), "the walk finished")
            self.assertFalse((root / ".pruning").exists())

    def test_worker_walk_is_bounded_once_the_worker_exits(self):
        # (design review R3: a non-daemon walk on a slow or hung disk held a retired worker, and the pools' and the
        # server's exits waited on it. Once the main thread is gone the walk stops after _EXIT_GRACE_S: the lease
        # released, no stamp.)
        ctx = self._fork()
        with tempfile.TemporaryDirectory() as td:
            self._folders(td, 100)
            t0 = time.monotonic()
            p = ctx.Process(target=_child_walk, args=(td, 0.1, 0.3))     # a 10 s walk
            p.start()
            p.join(20)
            took = time.monotonic() - t0
            self.assertFalse(p.is_alive())
            self.assertLess(took, 5.0, "the worker's exit waited the grace, not the walk")
            root = Path(td) / "mapdata-mirror"
            self.assertFalse((root / ".pruned").exists(), "an unfinished walk leaves no stamp")
            self.assertFalse((root / ".pruning").exists(), "the lease released at once")


@unittest.skipUnless(os.name == "nt", "Windows: a real mapping, junctions and the directory pin (the Windows PC)")
class MirrorWindowsTest(unittest.TestCase):
    def _entry(self, d, mt, nbytes=70000):
        import numpy as np
        d.mkdir(parents=True)
        hdr, _ = mapdata._pack(str(d / mapdata.PACK_FILE), {"big": np.zeros(nbytes, np.uint8)})
        (d / "ok").write_text("0 0\n" + mapdata.PACK_MARK + "\n[]\n", encoding="ascii")
        os.utime(d / "ok", (mt, mt))
        return hdr

    def test_mapped_pack_keeps_its_entry_until_unmapped(self):
        # (F6, design review T12: a really mapped pack. Whether NTFS deletes it is the open question; either way
        # never a pack without its ok, and it goes once unmapped)
        import gc
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10):
                hdr = self._entry(mroot / "a", 1000.0)
                self._entry(mroot / "b", 2000.0)
                view = mapdata._unpack(str(mroot / "a" / mapdata.PACK_FILE), hdr)
                mapdata.prune_mirror(td)
                ok, pack = (mroot / "a" / "ok").exists(), (mroot / "a" / mapdata.PACK_FILE).exists()
                print(f"\nF6: delete of a mapped pack.bin {'refused' if pack else 'done'}", file=sys.stderr)
                self.assertEqual(ok, pack, "never a pack without its ok")
                del view
                gc.collect()
                self._entry(mroot / "c", 3000.0)
                mapdata.prune_mirror(td)
            self.assertFalse((mroot / "a").exists())

    def _junction(self, target, link):
        import _winapi
        _winapi.CreateJunction(str(target), str(link))

    def _outside(self, td, mt):
        out = Path(td) / "outside"
        out.mkdir()
        (out / mapdata.PACK_FILE).write_bytes(b"p" * 100)
        (out / "notes.txt").write_bytes(b"n")
        (out / "ok").write_text("0 0\n" + mapdata.PACK_MARK + "\n[]\n", encoding="ascii")
        os.utime(out / "ok", (mt, mt))
        return out

    def test_junction_is_never_walked(self):
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            out = self._outside(td, 500.0)
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(mroot / "14" / "a", 1000.0)
                self._junction(out, mroot / "14" / "j")
                mapdata.prune_mirror(td)
            self.assertEqual(sorted(os.listdir(out)), ["notes.txt", "ok", mapdata.PACK_FILE])
            self.assertFalse((mroot / "14" / "a").exists())

    def test_entry_swapped_for_a_junction_after_the_walk(self):
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(mroot / "a", 1000.0)
                out = self._outside(td, 1000.0)

                def swap():
                    shutil.rmtree(mroot / "a")
                    self._junction(out, mroot / "a")
                with _after_walk(swap):
                    mapdata.prune_mirror(td)
            self.assertEqual(sorted(os.listdir(out)), ["notes.txt", "ok", mapdata.PACK_FILE])

    def test_case_variants_of_the_mirror_names(self):
        # (design review: readers open d/ok case-insensitively; a case-sensitive allowlist unlinked 'OK' and left
        # 'Pack.bin', markerless)
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            d = mroot / "a"
            d.mkdir(parents=True)
            (d / "Pack.bin").write_bytes(b"x" * 60000)
            (d / "OK").write_text("0 0\n" + mapdata.PACK_MARK + "\n[]\n", encoding="ascii")
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                mapdata.prune_mirror(td)
            self.assertFalse(d.exists())

    def test_directory_pin_blocks_a_writer_during_eviction(self):
        # (design review R1 fix (a): the entry folder held without FILE_SHARE_DELETE for the eviction; a writer's
        # clear of it cannot remove the folder, so it cannot rename its tmp over a half-evicted entry)
        with tempfile.TemporaryDirectory() as td:
            mroot = Path(td) / "mapdata-mirror"
            e = mroot / "a"
            got = []
            with mock.patch.object(mapdata, "MIRROR_MB", 0.01):
                self._entry(e, 1000.0)

                def fn(t, do):
                    r = do()
                    if t == str(e / mapdata.PACK_FILE) and not got:
                        got.append(mapdata.mirror_clear(str(e)))
                    return r
                with _unlink_hook(fn):
                    mapdata.prune_mirror(td)
            self.assertEqual(got, [False], "the writer's clear refused while the pruner held the folder")


# --- design 2 (tq1660-design2.md + its review): writers rename only, one pruner in the root process ------------------
def _arrays():
    import numpy as np
    return {"provenance": np.array([1], np.int32), "z": np.arange(100000, dtype=np.int32)}


def _layer_md(td):
    """A MapData stand-in (cache_dir td) and a layer file whose mirror folder is d."""
    md = object.__new__(mapdata.MapData)
    md.cache_dir = td
    lay = os.path.join(td, "mapdata", "1", "2", "3", "dem.npz")
    os.makedirs(os.path.dirname(lay), exist_ok=True)
    with open(lay, "wb") as f:
        f.write(b"x")
    return md, lay, Path(md._mirror_dir(lay))


def _old_entry(d, extra=(), ok=True, body=b"o" * 1000):
    d.mkdir(parents=True)
    (d / mapdata.PACK_FILE).write_bytes(body)
    if ok:
        (d / "ok").write_text("1 1\n" + mapdata.PACK_MARK + "\n[]\n", encoding="ascii")
    for n in extra:
        (d / n).write_bytes(b"f")


def _asides(d):
    return sorted(n for n in os.listdir(d.parent) if n.startswith(d.name + ".") and n.endswith(".old"))


def _tmps(d):
    return [n for n in os.listdir(d.parent) if n.endswith(".tmp")]


@contextlib.contextmanager
def _deletes():
    """Every os.unlink / os.remove / os.rmdir / shutil.rmtree recorded (their real calls made): [target path]."""
    got = []

    def make(real, tag):
        def call(p, *a, **kw):
            got.append((tag, _target(p, kw.get("dir_fd"))))
            return real(p, *a, **kw)
        return call
    with mock.patch("os.unlink", side_effect=make(os.unlink, "unlink")), \
            mock.patch("os.remove", side_effect=make(os.remove, "remove")), \
            mock.patch("os.rmdir", side_effect=make(os.rmdir, "rmdir")), \
            mock.patch("shutil.rmtree", side_effect=make(shutil.rmtree, "rmtree")):
        yield got


def _tree_state(top):
    """{relative path: (size, mtime_ns) or 'dir' or 'link'} of everything under top (links not followed)."""
    out = {}
    for dp, dns, fns in os.walk(top):
        for n in dns + fns:
            p = os.path.join(dp, n)
            st = os.lstat(p)
            rel = os.path.relpath(p, top)
            out[rel] = "link" if os.path.islink(p) else "dir" if os.path.isdir(p) else (st.st_size, st.st_mtime_ns)
    return out


class PublishTest(unittest.TestCase):
    """Writers publish by rename only (tmp -> d; an old d moved aside first), never deleting anything but the files
    they made in their own tmp (design 2 sec. 3a; review: the tmp made with mkdir + O_EXCL, never followed)."""

    def test_t1_symlinked_cache_dir_writes_one_tree(self):
        # (r3 P1-a: mirror_clear's abspath of '/A/link/../cache' cleaned /A/cache while the rename went to /B/cache)
        if os.name == "nt":
            self.skipTest("POSIX symlink resolution")
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            a, b = Path(td) / "A", Path(td) / "B"
            (b / "sub").mkdir(parents=True)
            a.mkdir()
            os.symlink(b / "sub", a / "link")
            cache = os.path.join(str(a), "link", "..", "cache")
            md, lay, d = _layer_md(cache)                  # (the layer and the mirror under /B/cache, the kernel's)
            real_d = Path(os.path.realpath(d))
            self.assertTrue(str(real_d).startswith(str(b)))
            lexical = Path(os.path.normpath(str(d)))       # (/A/cache/...: what abspath made of it)
            _old_entry(real_d, extra=("notes.txt",))
            _old_entry(lexical, extra=("mine.txt",))
            before = _tree_state(a / "cache")
            with mock.patch.object(md, "_mirror_note"):
                md._mirrored(None, "dem", lay, _arrays())
            self.assertEqual(_tree_state(a / "cache"), before, "nothing under /A/cache changed")
            self.assertTrue((real_d / "ok").read_text().startswith(md._stamp(lay)))
            self.assertEqual(len(_asides(real_d)), 1, "the old /B/cache entry is an aside")
            self.assertTrue((real_d.parent / _asides(real_d)[0] / "notes.txt").exists())

    def test_t2_worker_deletes_only_its_own_tmp(self):
        # (I3: a pool worker's whole delete set is the files it made in its own tmp; no walk, no lease, no thread)
        import multiprocessing
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            md, lay, d = _layer_md(td)
            _old_entry(d)
            threads = []
            real_thread = mapdata.threading.Thread

            def thread(*a, **kw):
                threads.append(kw.get("name"))
                return real_thread(*a, **kw)
            with mock.patch.object(multiprocessing, "parent_process", return_value=object()), \
                    mock.patch.object(mapdata.threading, "Thread", side_effect=thread), \
                    mock.patch("os.scandir", side_effect=AssertionError("a worker never walks")), \
                    _deletes() as got:
                md._mirrored(None, "dem", lay, _arrays())
                # a publish that fails (another published first) drops only its own tmp's files
                with mock.patch.object(mapdata, "_publish_rename", side_effect=OSError(errno.ENOTEMPTY, "x"),
                                       create=True):
                    md._mirrored(None, "dem", lay, _arrays())
            for tag, t in got:
                self.assertRegex(os.path.basename(os.path.dirname(t)) if tag != "rmdir" else os.path.basename(t),
                                 r"\.\d+\.\d+\.\d+\.tmp$", f"{tag} {t}: only its own tmp")
                self.assertNotEqual(tag, "rmtree")
            self.assertEqual(threads, [], "no thread")
            self.assertTrue((d / "ok").exists())
            self.assertEqual([n for n in os.listdir(Path(td) / "mapdata-mirror") if n.startswith(".pru")], [])
            self.assertEqual(_tmps(d), [])

    def test_t3_publish_races(self):
        # another writer publishes between the aside and our rename: ours dropped, theirs whole, one aside
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            md, lay, d = _layer_md(td)
            _old_entry(d)
            real = os.rename

            def rename(src, dst, *a, **kw):
                real(src, dst, *a, **kw)
                if os.fspath(dst).endswith(".old"):
                    _old_entry(d, body=b"T" * 10)       # (theirs: published in the gap)
            with mock.patch("os.rename", side_effect=rename), mock.patch.object(md, "_mirror_note"):
                got = md._mirrored(None, "dem", lay, _arrays())
            import numpy as np
            np.testing.assert_array_equal(got["z"], _arrays()["z"])
            self.assertEqual((d / mapdata.PACK_FILE).read_bytes(), b"T" * 10, "theirs whole")
            self.assertTrue((d / "ok").exists())
            self.assertEqual(len(_asides(d)), 1)
            self.assertEqual(_tmps(d), [])
        # the aside refused (a Windows lock on the old entry): old entry whole with its ok, tmp gone, arrays returned
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            md, lay, d = _layer_md(td)
            _old_entry(d)
            real = os.rename

            def rename(src, dst, *a, **kw):
                if os.fspath(dst).endswith(".old"):
                    raise PermissionError(errno.EACCES, "simulated sharing violation", os.fspath(src))
                return real(src, dst, *a, **kw)
            with mock.patch("os.rename", side_effect=rename), mock.patch.object(md, "_mirror_note"):
                got = md._mirrored(None, "dem", lay, _arrays())
            np.testing.assert_array_equal(got["z"], _arrays()["z"])
            self.assertEqual((d / mapdata.PACK_FILE).read_bytes(), b"o" * 1000)
            self.assertTrue((d / "ok").read_text().startswith("1 1"))
            self.assertEqual(_tmps(d), [])
            self.assertEqual(_asides(d), [])

    def _writers(self, td):
        """[(name, the folder, write())]: the 4 writers, each over its own folder."""
        import roadsurf3
        md, lay, d = _layer_md(td)
        dec = Path(td) / "mapdata-mirror" / "1" / "2" / "3" / "roads.dec"
        lanes = Path(td) / "mapdata-mirror" / "1" / "2" / "3" / "roads.lanes"
        rp = Path(td) / "mapdata-mirror" / "9" / "9" / "9"

        class Md:
            def roads_product_dir(self, key, name):
                return str(lanes)

            def roads_stamp(self, cell):
                return "s"

            def roads_complete(self, k, f):
                return True

        def mirrored():
            with mock.patch.object(md, "_mirror_note"):
                md._mirrored(None, "dem", lay, _arrays())

        def repack():
            md._repack(str(rp), "9 9", _arrays())
        return [("_mirrored", d, mirrored), ("_repack", rp, repack),
                ("roadlayercache._write", dec, lambda: roadlayercache._write(str(dec), "new", [], b"abc", {})),
                ("roadsurf3._disk_store", lanes,
                 lambda: roadsurf3._disk_store(Md(), "k", "new", {"g": 1}, [("c", object())]))]

    def test_t4_writers_over_a_foreign_file_or_a_markerless_folder(self):
        # (published; the old folder moved aside whole, its foreign file in it: nothing deleted by the writer)
        for case in ("foreign", "markerless"):
            with tempfile.TemporaryDirectory() as td:
                td = os.path.realpath(td)
                for name, d, write in self._writers(td):
                    with self.subTest(case=case, writer=name):
                        _old_entry(d, extra=("notes.txt",) if case == "foreign" else (), ok=case == "foreign")
                        write()
                        self.assertTrue((d / "ok").exists(), "published")
                        self.assertNotIn(b"\r\n", (d / "ok").read_bytes(), "ok written with \\n on every OS")
                        self.assertFalse((d / "notes.txt").exists())
                        self.assertEqual(len(_asides(d)), 1, "the old folder an aside")
                        old = d.parent / _asides(d)[0]
                        self.assertEqual((old / mapdata.PACK_FILE).read_bytes(), b"o" * 1000)
                        self.assertEqual(_tmps(d), [])

    def test_tn2_planted_tmp_name_and_swapped_parent(self):
        # (review P2 hardening, probe 1: a link at the tmp name made the writer truncate and then unlink an outside
        # pack.bin; a planted folder there was reused)
        if not getattr(mapdata, "_DIR_FD", False):
            self.skipTest("descriptor writer (POSIX)")
        import itertools
        import threading
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            md, lay, d = _layer_md(td)
            out = Path(td) / "outside"
            out.mkdir()
            (out / mapdata.PACK_FILE).write_bytes(b"keep")
            (out / "ok").write_text("keep", encoding="ascii")
            d.parent.mkdir(parents=True)
            pre = f"{d.name}.{os.getpid()}.{threading.get_ident()}"
            os.symlink(out, d.parent / f"{pre}.5.tmp")                 # a link at the first tmp name
            os.symlink(out, d.parent / f"{pre}.tmp")                   # (and at c14763daf's)
            (d.parent / f"{pre}.6.tmp").mkdir()                         # and a folder at the second
            (d.parent / f"{pre}.6.tmp" / "theirs").write_bytes(b"t")
            before = _tree_state(out)
            with mock.patch.object(mapdata, "_SEQ", itertools.count(5), create=True), \
                    mock.patch.object(md, "_mirror_note"):
                md._mirrored(None, "dem", lay, _arrays())
            self.assertEqual(_tree_state(out), before, "nothing outside written or unlinked")
            self.assertEqual(os.listdir(d.parent / f"{pre}.6.tmp"), ["theirs"], "a planted folder not reused")
            self.assertTrue((d / "ok").exists())
        # the parent swapped for a link between the tmp's making and the publish: the renames stay in the parent
        # opened at the start, nothing in the link's target renamed
        with tempfile.TemporaryDirectory() as td:
            td = os.path.realpath(td)
            md, lay, d = _layer_md(td)
            out = Path(td) / "outside"
            _old_entry(out / d.name)
            before = _tree_state(out)
            real, done = os.rename, []

            def rename(src, dst, *a, **kw):
                if not done:
                    done.append(1)
                    real(str(d.parent), str(d.parent) + ".moved")
                    os.symlink(out, d.parent)
                return real(src, dst, *a, **kw)
            d.parent.mkdir(parents=True)
            with mock.patch("os.rename", side_effect=rename), mock.patch.object(md, "_mirror_note"):
                md._mirrored(None, "dem", lay, _arrays())
            self.assertEqual(_tree_state(out), before, "nothing in the link's target renamed or written")


def _fd_path(p):
    """The folder an os.scandir / os.open argument names: a descriptor resolved through /proc, else the path."""
    if isinstance(p, int):
        return os.readlink(f"/proc/self/fd/{p}")
    return os.path.abspath(os.fspath(p))


def _entries(mroot, n, nbytes=20000, t0=1000.0, names=None):
    """n pack entries under mroot/14 (ok mtimes t0, t0 + 10, ...): their folders."""
    out = []
    for i in range(n):
        d = Path(mroot) / "14" / (names[i] if names else f"e{i}")
        d.mkdir(parents=True)
        (d / mapdata.PACK_FILE).write_bytes(b"x" * nbytes)
        (d / "ok").write_text(PACK_OK, encoding="ascii")
        os.utime(d / "ok", (t0 + 10 * i, t0 + 10 * i))
        out.append(d)
    return out


def _no_payload_without_ok(test, mroot):
    for dp, dns, fns in os.walk(mroot):
        if any(f in (mapdata.PACK_FILE, roadlayercache.BLOB) or f.endswith(".npy") for f in fns):
            test.assertIn("ok", fns, f"{dp}: a payload without its ok is never counted again")


class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _pruner(td, credit=0.0):
    """A _Pruner on cache td, not started (driven by step()), its clock patched, its first look taken."""
    p = mapdata._Pruner(td)
    p.clock = _Clock()
    p.credit = credit
    p.step()
    return p


THR = 0.10 * 1e6 / 8                 # (the credit threshold at MIRROR_MB 0.10)


class SignalTest(unittest.TestCase):
    """Pool workers never prune: they append to <mirror>/.grew, one byte per MiB written (design 2 sec. 3b)."""

    def setUp(self):
        mapdata._signal_reset()
        self.td = os.path.realpath(tempfile.mkdtemp())
        self.root = Path(self.td) / "mapdata-mirror"
        self.root.mkdir()
        self.grew = self.root / ".grew"

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)
        mapdata._signal_reset()

    def test_t5_signal_bytes_and_carry(self):
        mapdata._signal(str(self.root), 10)
        self.assertEqual(self.grew.stat().st_size, 1, "the first note always signals (a one-job worker)")
        mapdata._signal(str(self.root), 3 * mapdata.SIGNAL_UNIT)
        self.assertEqual(self.grew.stat().st_size, 4)
        mapdata._signal(str(self.root), mapdata.SIGNAL_UNIT // 2)
        self.assertEqual(self.grew.stat().st_size, 4, "under a MiB: carried")
        real = os.open

        def emfile(p, *a, **kw):
            if os.fspath(p).endswith(".grew"):
                raise OSError(errno.EMFILE, "Too many open files")
            return real(p, *a, **kw)
        with mock.patch("os.open", side_effect=emfile):
            mapdata._signal(str(self.root), mapdata.SIGNAL_UNIT)      # (1.5 MiB carried: the append failed)
        self.assertEqual(self.grew.stat().st_size, 4)
        mapdata._signal(str(self.root), mapdata.SIGNAL_UNIT // 2)
        self.assertEqual(self.grew.stat().st_size, 6, "the carry kept across the failure")

    def test_t5_linked_signal_never_followed(self):
        if os.name == "nt":
            self.skipTest("POSIX symlink")
        out = Path(self.td) / "outside.bin"
        out.write_bytes(b"abc")
        os.utime(out, (1000, 1000))
        os.symlink(out, self.grew)
        mapdata._signal(str(self.root), 5 * mapdata.SIGNAL_UNIT)
        self.assertEqual((out.stat().st_size, out.stat().st_mtime), (3, 1000))

    def test_tn3_fifo_hardlink(self):
        if os.name == "nt":
            self.skipTest("POSIX fifo and hard link")
        import threading
        os.mkfifo(self.grew)
        t = threading.Thread(target=mapdata._signal, args=(str(self.root), 5 * mapdata.SIGNAL_UNIT), daemon=True)
        t.start()
        t.join(2.0)
        self.assertFalse(t.is_alive(), "a FIFO at .grew never blocks the worker")
        os.remove(self.grew)
        out = Path(self.td) / "outside.bin"
        out.write_bytes(b"abc")
        os.link(out, self.grew)
        mapdata._signal(str(self.root), 5 * mapdata.SIGNAL_UNIT)
        self.assertEqual(out.stat().st_size, 3, "a hard link (nlink 2) gets no append")


class PrunerTest(unittest.TestCase):
    """The one pruner of a root process (design 2 sec. 4 + review)."""

    def setUp(self):
        mapdata._signal_reset()
        self.td = os.path.realpath(tempfile.mkdtemp())
        self.mroot = Path(self.td) / "mapdata-mirror"
        self.mroot.mkdir()
        self.mb = mock.patch.object(mapdata, "MIRROR_MB", 0.10)
        self.mb.start()
        self.auto = mock.patch.object(mapdata, "AUTO_PRUNE", False, create=True)
        self.auto.start()
        self.ps = []

    def tearDown(self):
        for p in self.ps:
            p.stop.set()
            if p.root is not None:
                p.root.close()
        mapdata.stop_pruner(timeout=0)
        self.auto.stop()
        self.mb.stop()
        shutil.rmtree(self.td, ignore_errors=True)
        mapdata._signal_reset()

    def _p(self, credit=0.0, td=None):
        p = _pruner(td or self.td, credit)
        self.ps.append(p)
        return p

    def _work(self, n=1, nbytes=40 * 10 ** 6):
        """n one-job pool workers, each noting nbytes (each a new process: its carry new)."""
        for _ in range(n):
            mapdata._signal_reset()
            mapdata._signal(str(self.mroot), nbytes)

    def test_t7_workers_signals_prune_in_main(self):
        # ("keep worker pruning"; r3: workers rotated out before they walked)
        p = self._p()
        dirs = _entries(self.mroot, 8)                   # 160 KB over the 100 KB cap
        self.assertIsNone(p.step(), "no credit yet")
        self._work(8)
        removed, complete = p.step()
        self.assertTrue(complete)
        left = sum(d.exists() for d in dirs)
        self.assertEqual(left, 4, "cut to the 80 KB target, oldest first")
        self.assertFalse(dirs[0].exists())
        self.assertTrue(dirs[7].exists())

    def test_t8_throttle(self):
        p = self._p()
        n = mock.patch.object(mapdata, "_pass", wraps=mapdata._pass)
        with n as calls:
            self._work(1, 3 * THR)
            p.step()
            self._work(1, 3 * THR)
            p.clock.t += 10
            p.step()
            self.assertEqual(calls.call_count, 1, "two thresholds inside MIRROR_PRUNE_S: one pass")
            p.clock.t += mapdata.MIRROR_PRUNE_S
            p.step()
            self.assertEqual(calls.call_count, 2)

    def test_t9_credit_kept_until_a_complete_pass(self):
        p = self._p()
        _entries(self.mroot, 3)
        p.note(THR)
        with mock.patch.object(mapdata, "_pass", return_value=(0, False)):
            p.step()
        self.assertGreaterEqual(p.credit, THR, "an incomplete pass keeps the credit")
        self.assertEqual(p.wait, mapdata.MIRROR_RETRY_S)
        p.clock.t += 1
        p.note(THR)
        with mock.patch.object(mapdata, "_pass", side_effect=AssertionError("throttled")):
            p.step()
        self.assertGreaterEqual(p.credit, 2 * THR, "kept while throttled")
        p.clock.t += mapdata.MIRROR_RETRY_S
        p.step()
        self.assertLess(p.credit, THR, "reduced after a complete pass")
        self.assertEqual(p.wait, mapdata.MIRROR_PRUNE_S)

    def test_t10_emfile_in_the_chain_root_and_subfolder(self):
        if not mapdata._DIR_FD:
            self.skipTest("descriptor chain")
        for where in ("chain", "root", "sub"):
            with self.subTest(where):
                shutil.rmtree(self.mroot)
                self.mroot.mkdir()
                dirs = _entries(self.mroot, 8)
                p = self._p()
                p.note(THR)
                real_open, real_scandir = os.open, os.scandir

                def opn(path, flags, *a, **kw):
                    if where == "chain" and kw.get("dir_fd") is not None and os.fspath(path) == "14" \
                            and not getattr(opn, "walking", False):
                        raise OSError(errno.EMFILE, "Too many open files")
                    return real_open(path, flags, *a, **kw)

                def scandir(x="."):
                    target = _fd_path(x)
                    if (where == "root" and target == str(self.mroot)) or \
                            (where == "sub" and target == str(dirs[5])):
                        raise OSError(errno.EMFILE, "Too many open files")
                    return real_scandir(x)
                ctx = [mock.patch("os.open", side_effect=opn), mock.patch("os.scandir", side_effect=scandir)]
                if where == "chain":
                    ctx.append(_after_walk(lambda: setattr(opn, "walking", False)))
                    opn.walking = True
                with contextlib.ExitStack() as st:
                    for c in ctx:
                        st.enter_context(c)
                    removed, complete = p.step()
                self.assertFalse(complete)
                self.assertGreaterEqual(p.credit, THR, "credit whole")
                self.assertEqual(p.wait, mapdata.MIRROR_RETRY_S)
                _no_payload_without_ok(self, self.mroot)
                p.clock.t += 5
                self.assertIsNone(p.step(), "not again before MIRROR_RETRY_S")
                p.clock.t += mapdata.MIRROR_RETRY_S
                self.assertTrue(p.step()[1], "then complete")

    def test_t11_unreadable_ok_and_eio(self):
        d = self.mroot / "14" / "legacy"
        d.mkdir(parents=True)
        (d / "lonlat.npy").write_bytes(b"x" * 150000)
        (d / "ok").write_text("1 1\nlonlat\n", encoding="ascii")
        os.utime(d / "ok", (1000, 1000))
        for how, ctx in _paths():
            with self.subTest(how), ctx, mock.patch.object(mapdata, "_read_small", return_value=None), \
                    mock.patch("builtins.open", side_effect=PermissionError(errno.EACCES, "x")):
                mapdata.prune_mirror(self.td)
            self.assertTrue((d / "ok").exists())
            self.assertTrue((d / "lonlat.npy").exists(), f"{how}: an unreadable ok: nothing unlinked")
        e = _entries(self.mroot, 1, nbytes=150000, t0=900.0, names=["pack"])[0]
        for how, ctx in _paths():
            real_stat, real_lstat = os.stat, os.lstat

            def eio(real):
                def call(p, *a, **kw):
                    if os.path.basename(os.fspath(p)) == mapdata.PACK_FILE:
                        raise OSError(errno.EIO, "I/O error")
                    return real(p, *a, **kw)
                return call
            with self.subTest(how), ctx, _after_walk(lambda: None), \
                    mock.patch("os.stat", side_effect=eio(real_stat)), mock.patch("os.lstat", side_effect=eio(real_lstat)):
                mapdata.prune_mirror(self.td)
            self.assertTrue((e / "ok").exists(), f"{how}: EIO on the pack's lstat keeps ok")

    def test_t12_crlf_pack_marker(self):
        d = self.mroot / "14" / "crlf"
        d.mkdir(parents=True)
        (d / mapdata.PACK_FILE).write_bytes(b"x" * 150000)
        (d / "stray.npy").write_bytes(b"s" * 50000)
        (d / "ok").write_bytes(b"1 1\r\n" + mapdata.PACK_MARK.encode() + b"\r\n[]\r\n")
        os.utime(d / "ok", (1000, 1000))
        r = mapdata._Root(self.td)
        self.assertTrue(r.ready())
        try:
            entries, asides, total, failed = mapdata._walk_mirror(r)
        finally:
            r.close()
        self.assertLess(total, 150100, "a stray .npy in a pack entry is not counted")
        for how, ctx in _paths():
            with self.subTest(how), ctx:
                mapdata.prune_mirror(self.td)
                self.assertTrue((d / "stray.npy").exists(), f"{how}: \\r\\n marker read as a pack entry")

    def test_t13_cap_guard_order(self):
        names = ["L1", "U1", "U2", "U3", "U4", "U5", "L2", "L3"]
        dirs = dict(zip(names, _entries(self.mroot, 8, names=names)))
        with _locked(*(dirs[n] / mapdata.PACK_FILE for n in ("L1", "L2", "L3"))):
            p = self._p(credit=THR)
            self.assertIsNone(p.step())         # (the first look took the credit)
            p.note(THR)
            p.clock.t += mapdata.MIRROR_PRUNE_S
            p.step()
        for n in ("U4", "U5"):
            self.assertTrue(dirs[n].exists(), f"{n} survives: from the first locked entry only the cap is met")
        self.assertFalse(dirs["U3"].exists())
        # all locked: complete, no 30 s retry
        shutil.rmtree(self.mroot)
        self.mroot.mkdir()
        dirs = _entries(self.mroot, 8)
        with _locked(*(d / mapdata.PACK_FILE for d in dirs)):
            p.note(THR)
            p.clock.t += mapdata.MIRROR_PRUNE_S
            removed, complete = p.step()
        self.assertTrue(complete)
        self.assertEqual(p.wait, mapdata.MIRROR_PRUNE_S)

    def test_t15_root_swapped_after_the_pin(self):
        if os.name == "nt":
            self.skipTest("POSIX: the fd pin")
        p = self._p()
        out = Path(self.td) / "outside"
        o = _entries(out, 8)
        (out / ".grew").write_bytes(b"\0" * 300)
        before = _tree_state(out)
        os.rename(self.mroot, str(self.mroot) + ".was")
        os.symlink(out, self.mroot)
        p.note(10 * THR)
        p.clock.t += mapdata.MIRROR_PRUNE_S
        p.step()
        self.assertEqual(_tree_state(out), before, "a root swapped for a link: the pass does nothing")
        self.assertTrue(o[0].exists())
        # a real folder at the name again (degrade_run's rmtree, then a new mirror): pinned again, pruned
        os.remove(self.mroot)
        self.mroot.mkdir()
        dirs = _entries(self.mroot, 8)
        p.note(10 * THR)
        p.clock.t += mapdata.MIRROR_PRUNE_S
        p.step()
        self.assertFalse(dirs[0].exists(), "re-pinned on a real folder")
        self.assertEqual(_tree_state(out), before)

    def test_linked_root_at_the_first_pin_is_followed(self):
        # (review P3: base's os.walk followed a symlinked mapdata-mirror, e.g. to an SD card)
        if os.name == "nt":
            self.skipTest("POSIX symlink")
        os.rmdir(self.mroot)
        store = Path(self.td) / "sd"
        dirs = _entries(store, 8)
        os.symlink(store, self.mroot)
        p = self._p(credit=THR)
        self.assertFalse(dirs[0].exists())
        self.assertTrue(dirs[7].exists())
        del p

    def test_t16_aside_swapped_for_a_link_after_the_walk(self):
        if os.name == "nt":
            self.skipTest("POSIX symlink")
        out = Path(self.td) / "outside"
        out.mkdir()
        (out / "ok").write_text("x", encoding="ascii")
        (out / mapdata.PACK_FILE).write_bytes(b"p")
        a = self.mroot / "14" / "3.1.2.0.old"
        a.mkdir(parents=True)
        (a / "ok").write_text("x", encoding="ascii")
        before = _tree_state(out)

        def swap():
            os.rename(a, str(a) + "x")
            os.symlink(out, a)
        for how, ctx in _paths():
            with self.subTest(how), ctx, _after_walk(swap):
                mapdata.prune_mirror(self.td)
            self.assertEqual(_tree_state(out), before)
            os.remove(a)
            os.rename(str(a) + "x", a)

    def test_t17_asides(self):
        a = self.mroot / "14" / "3.77.88.1.old"
        a.mkdir(parents=True)
        for n in ("ok", mapdata.PACK_FILE, "notes.txt"):
            (a / n).write_bytes(b"a" * 10)
        (a / "sub").mkdir()
        (a / "sub" / "x.npy").write_bytes(b"s")
        not_aside = self.mroot / "14" / "x.old"
        not_aside.mkdir()
        (not_aside / "f").write_bytes(b"f")
        if os.name != "nt":
            out = Path(self.td) / "outside"
            out.mkdir()
            (out / "keep").write_bytes(b"k")
            os.symlink(out, a / "link")
        p = self._p(credit=THR)                 # (under the cap: asides swept whatever the total)
        self.assertTrue(not_aside.exists(), "x.old (no numeric parts) is not an aside")
        if os.name != "nt":
            self.assertTrue((out / "keep").exists(), "a link inside an aside is not followed")
            self.assertTrue(os.path.islink(a / "link"), "and left")
            self.assertFalse((a / "ok").exists())
            self.assertFalse((a / "sub").exists(), "a subfolder of an aside swept too (review Tn6)")
        else:
            self.assertFalse(a.exists())
        # a locked file keeps the aside's ok, counted; it does not flip the goal to the cap
        b = self.mroot / "14" / "4.77.88.2.old"
        b.mkdir(parents=True)
        (b / "ok").write_bytes(b"o")
        (b / mapdata.PACK_FILE).write_bytes(b"x" * 90000)
        with _locked(b / mapdata.PACK_FILE):
            p.note(THR)
            p.clock.t += mapdata.MIRROR_PRUNE_S
            self.assertTrue(p.step()[1])
        self.assertTrue((b / "ok").exists())
        r = mapdata._Root(self.td)
        r.ready()
        try:
            self.assertGreaterEqual(mapdata._walk_mirror(r)[2], 90000, "the locked aside counted")
        finally:
            r.close()

    def test_tn6_aside_holding_a_markerless_tree(self):
        a = self.mroot / "v2" / "roads" / "14" / "1" / "2.5.6.7.old"
        (a / "older" / "deeper").mkdir(parents=True)
        (a / "older" / "deeper" / "a.npy").write_bytes(b"x" * 1000)
        (a / "older" / mapdata.PACK_FILE).write_bytes(b"x" * 1000)
        r = mapdata._Root(self.td)
        r.ready()
        try:
            self.assertGreaterEqual(mapdata._walk_mirror(r)[2], 2000, "counted")
        finally:
            r.close()
        self._p(credit=THR)
        self.assertFalse(a.exists(), "removed")

    def test_t18_two_pruners_one_snapshot(self):
        # (r3: 3 x 39 MB under 100 MB: two passes from one snapshot left 39 MB, not 78)
        dirs = _entries(self.mroot, 3, nbytes=39000)
        ra, rb = mapdata._Root(self.td), mapdata._Root(self.td)
        ra.ready(), rb.ready()
        try:
            wa, wb = mapdata._walk_mirror(ra), mapdata._walk_mirror(rb)
            mapdata._pass(ra, walked=wa)
            mapdata._pass(rb, walked=wb)
        finally:
            ra.close(), rb.close()
        self.assertEqual(sum(d.exists() for d in dirs), 2, "78 KB left, not 39")
        # interleaved inside one legacy entry: never payload without ok
        shutil.rmtree(self.mroot)
        self.mroot.mkdir()
        d = self.mroot / "14" / "leg"
        d.mkdir(parents=True)
        for n in ("a", "b", "c"):
            (d / f"{n}.npy").write_bytes(b"x" * 50000)
        (d / "ok").write_text("1 1\na\nb\nc\n", encoding="ascii")
        os.utime(d / "ok", (1000, 1000))
        ra, rb = mapdata._Root(self.td), mapdata._Root(self.td)
        ra.ready(), rb.ready()
        seen = []
        try:
            wa, wb = mapdata._walk_mirror(ra), mapdata._walk_mirror(rb)

            def fn(t, do):
                do()
                if not seen:
                    seen.append(1)
                    mapdata._pass(rb, walked=wb)     # B's whole eviction inside A's
                _no_payload_without_ok(self, self.mroot)
            with _unlink_hook(fn):
                mapdata._pass(ra, walked=wa)
        finally:
            ra.close(), rb.close()
        self.assertFalse(d.exists())

    def test_t19_tn4_shutdown(self):
        import threading
        _entries(self.mroot, 8)
        gate, entered = threading.Event(), threading.Event()
        real = os.scandir

        def scandir(x="."):
            entered.set()
            gate.wait(10)
            return real(x)
        with mock.patch.object(mapdata, "AUTO_PRUNE", True), mock.patch("os.scandir", side_effect=scandir):
            p = mapdata.start_pruner(self.td)
            self.assertTrue(entered.wait(5))
            self.assertTrue(p.thread.daemon)
            fd = p.root.fd
            ident = os.fstat(fd)[:2] if fd is not None else None
            t0 = time.monotonic()
            mapdata.stop_pruner(timeout=0.2)
            self.assertLess(time.monotonic() - t0, 1.0)
            if fd is not None:
                self.assertEqual(os.fstat(fd)[:2], ident, "the blocked pass's root fd never closed under it")
            gate.set()
            p.thread.join(5)
            self.assertFalse(p.thread.is_alive())
        _no_payload_without_ok(self, self.mroot)
        # stop set mid-eviction: the entry keeps its ok
        stop = threading.Event()

        def fn(t, do):
            do()
            stop.set()
        d = _entries(self.mroot / "x", 1, nbytes=200000)[0]
        (d / "a.npy").write_bytes(b"x")     # (not a payload of a pack entry)
        r = mapdata._Root(self.td)
        r.ready()
        try:
            with _unlink_hook(fn):
                removed, complete = mapdata._pass(r, stop)
        finally:
            r.close()
        self.assertFalse(complete)
        _no_payload_without_ok(self, self.mroot)

    def test_t19_process_with_a_blocked_pruner_exits(self):
        import subprocess
        code = ("import os, sys, threading; sys.path.insert(0, %r); import mapdata\n"
                "ev = threading.Event(); os.scandir = lambda *a, **k: ev.wait()\n"
                "mapdata.AUTO_PRUNE = True; p = mapdata.start_pruner(%r)\n"
                "import time; time.sleep(0.3); mapdata.stop_pruner(timeout=0.2)\n") % (str(HERE), self.td)
        t0 = time.monotonic()
        r = subprocess.run([sys.executable, "-c", code], timeout=30, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        took = time.monotonic() - t0
        r0 = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import mapdata" % str(HERE)],
                            timeout=30)
        self.assertEqual(r0.returncode, 0)
        self.assertLess(took, 3.0 + (time.monotonic() - t0 - took), "exits within 3 s of the import's own time")

    def test_t20_thread_start_failure(self):
        import multiprocessing
        md, lay, d = _layer_md(self.td)
        with mock.patch.object(mapdata, "AUTO_PRUNE", True), \
                mock.patch.object(multiprocessing, "parent_process", return_value=None), \
                mock.patch.object(mapdata.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            got = md._mirrored(None, "dem", lay, _arrays())
            import numpy as np
            np.testing.assert_array_equal(got["z"], _arrays()["z"])
            p = mapdata._pruners.get(self.td)
            self.assertIsNotNone(p, "registered: its credit kept")
            self.assertGreaterEqual(p.credit, THR)
            self.assertIsNone(p.thread)
        md._mirror_note(1)
        self.assertIsNone(p.thread, "retried at most once a second")
        with mock.patch.object(mapdata, "AUTO_PRUNE", True), mock.patch("time.monotonic", return_value=time.monotonic() + 2):
            md._mirror_note(1)
        self.assertIsNotNone(p.thread, "retried")

    def test_t21_one_pruner_per_root_process(self):
        import multiprocessing
        import threading
        md, lay, d = _layer_md(self.td)
        with mock.patch.object(mapdata, "AUTO_PRUNE", True), \
                mock.patch.object(multiprocessing, "parent_process", return_value=object()):
            md._mirror_note(5 * 10 ** 6)
        self.assertEqual(mapdata._pruners, {}, "a pool worker starts no pruner")
        self.assertTrue((self.mroot / ".grew").exists(), "it signals")
        with mock.patch.object(mapdata, "AUTO_PRUNE", True):
            ts = [threading.Thread(target=md._mirror_note, args=(10 ** 6,)) for _ in range(8)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(list(mapdata._pruners), [self.td])
        self.assertEqual(sum(t.name == "mapdata-mirror-prune" for t in threading.enumerate()), 1)

    def test_tn5_two_cache_dirs(self):
        other = os.path.realpath(tempfile.mkdtemp())
        try:
            a = _entries(self.mroot, 8)
            b = _entries(Path(other) / "mapdata-mirror", 8)
            self._p(credit=THR)
            self._p(credit=THR, td=other)
            self.assertFalse(a[0].exists())
            self.assertFalse(b[0].exists())
        finally:
            shutil.rmtree(other, ignore_errors=True)

    def test_t6_signal_tampering(self):
        p = self._p()
        grew = self.mroot / ".grew"
        grew.write_bytes(b"\0" * 10 ** 6)                   # grown by hand
        with mock.patch.object(mapdata, "_pass", wraps=mapdata._pass) as calls:
            p.step()
            with open(grew, "ab") as f:
                f.write(b"\0" * 10 ** 6)
            p.clock.t += 10
            p.step()
            self.assertEqual(calls.call_count, 1, "at most one pass per MIRROR_PRUNE_S")
        c = p.credit
        os.truncate(grew, 3)
        p.step()
        self.assertAlmostEqual(p.credit - c, THR, msg="shrunk: one threshold")
        # replaced by another inode, larger: not read as a size delta
        os.remove(grew)
        grew.write_bytes(b"\0" * 10)
        p.step()
        c = p.credit
        g2 = self.mroot / ".grew2"
        g2.write_bytes(b"\0" * 13)
        os.replace(g2, grew)
        p.step()
        self.assertAlmostEqual(p.credit - c, THR + 13 * mapdata.SIGNAL_UNIT)
        # content is never read nor opened by main
        grew.write_bytes(b"../../x\n")
        opened = []
        real_open, real_bopen = os.open, open

        def rec(real):
            def call(f, *a, **kw):
                if os.path.basename(os.fspath(f)) == ".grew":
                    opened.append(f)
                return real(f, *a, **kw)
            return call
        with mock.patch("os.open", side_effect=rec(real_open)), mock.patch("builtins.open", side_effect=rec(real_bopen)):
            p.step()
        self.assertEqual(opened, [])
        if os.name != "nt":
            out = Path(self.td) / "outside"
            out.write_bytes(b"abc")
            os.utime(out, (1000, 1000))
            os.remove(grew)
            os.symlink(out, grew)
            c = p.credit
            p.step()
            os.remove(grew)
            grew.mkdir()
            p.step()
            self.assertEqual((out.stat().st_size, out.stat().st_mtime), (3, 1000))
            self.assertLessEqual(p.credit - c, THR, "a link or a folder: no signal of its own size")


class HostTest(unittest.TestCase):
    def test_every_pool_host_starts_the_pruner(self):
        # (review risk 1: a host whose main writes nothing never started a pruner; its workers only signal)
        root = HERE.parent
        for rel in ("server/earthd.py", "server/sharehelper.py", "tools/bake_area.py", "tools/build_decisions.py",
                    "tools/build_cip.py", "tools/build_lidarz.py", "tools/rebaseroads.py", "tools/portcheck/build.py",
                    "tools/roadscan/buildtiles.py", "tools/widecorpus/build.py"):
            with self.subTest(rel):
                self.assertIn("start_pruner(", (root / rel).read_text(encoding="utf-8"))

    def test_tn1_host_without_mapdata_and_spawn_workers(self):
        import multiprocessing
        td = os.path.realpath(tempfile.mkdtemp())
        try:
            mroot = Path(td) / "mapdata-mirror"
            mroot.mkdir()
            with mock.patch.object(mapdata, "MIRROR_MB", 0.10), mock.patch.object(mapdata, "AUTO_PRUNE", False,
                                                                                    create=True), \
                    mock.patch.object(mapdata, "MIRROR_PRUNE_S", 0.0):
                p = mapdata.start_pruner(td)
                deadline = time.monotonic() + 20
                while p.passes < 1 and time.monotonic() < deadline:     # (its start pass, on an empty mirror)
                    time.sleep(0.02)
                dirs = _entries(mroot, 8)
                ctx = multiprocessing.get_context("spawn")
                w = ctx.Process(target=_spawn_worker, args=(td,))
                w.start()
                w.join(60)
                self.assertEqual(w.exitcode, 0)
                deadline = time.monotonic() + 20
                with mock.patch.object(mapdata, "POLL_S", 0.05):
                    p.wake()
                    while dirs[0].exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                self.assertFalse(dirs[0].exists(), "the host's pruner cut the mirror on its workers' signals")
        finally:
            mapdata.stop_pruner(timeout=1)
            shutil.rmtree(td, ignore_errors=True)


def _spawn_worker(td):
    """A pool worker of a host: its MapData's notes (no MapData of the host's own)."""
    sys.path.insert(0, str(HERE))
    import mapdata as m
    md = object.__new__(m.MapData)
    md.cache_dir = td
    md._mirror_note(40 * 10 ** 6)


if __name__ == "__main__":
    unittest.main()
