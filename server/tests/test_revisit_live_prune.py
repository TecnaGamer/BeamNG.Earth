"""Tests for mid-session throttled, cross-process locked revisit live_prune."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import revisitpack  # noqa: E402


class RevisitLivePruneTest(unittest.TestCase):
    def setUp(self):
        # (the tests' small packs rotate at once: the background prune that starts would hold the lock they call with)
        self.bg = revisitpack.Store._bg_live_prune
        hold = mock.patch.object(revisitpack.Store, "_bg_live_prune", lambda st: None)
        hold.start()
        self.addCleanup(hold.stop)

    def test_live_prune_evicts_aged_packs_protects_heads_recent_and_pinned(self):
        with tempfile.TemporaryDirectory() as td:
            try:
                pdir = Path(td) / "revisit" / revisitpack.SUBDIR
                pdir.mkdir(parents=True, exist_ok=True)
                st = revisitpack.store_for(td)
                pinned_k = "a" * 40
                drop_k = "b" * 40
                head_k = "c" * 40
                p_blob = bytes(((i * 131 + 17) ^ (i >> 3)) & 0xFF for i in range(2048))
                d_blob = bytes(((i * 197 + 53) ^ (i >> 2)) & 0xFF for i in range(2048))
                h_blob = bytes(((i * 251 + 91) ^ (i >> 4)) & 0xFF for i in range(2048))
                with mock.patch.object(revisitpack, "PACK_BYTES", 512):
                    st.put("far", pinned_k, p_blob)
                    st.put("far", drop_k, d_blob)
                    st.put("far", head_k, h_blob)

                packs_before, _ = revisitpack.list_packs(td)
                self.assertGreaterEqual(len(packs_before), 3)
                wall_now = time.time() + 7200.0
                for name, _sz, _mt in packs_before[:-1]:
                    for suf in (revisitpack.PACK_SUFFIX, revisitpack.INDEX_SUFFIX):
                        p = pdir / (name + suf)
                        os.utime(p, (wall_now - 3600.0, wall_now - 3600.0))

                removed, left = revisitpack.live_prune(
                    td, max_bytes=3000, pinned={pinned_k}, protect_s=600.0, now=wall_now, force=True
                )
                self.assertGreaterEqual(removed, 1)
                self.assertGreaterEqual(left, 0)
                # Pinned item was copied forward and remains readable; active writer head remains readable.
                self.assertEqual(st.get("far", pinned_k), p_blob)
                self.assertEqual(st.get("far", head_k), h_blob)

                # Throttle skips an immediate non-forced repeat call within LIVE_PRUNE_S.
                r2, left2 = revisitpack.live_prune(
                    td, max_bytes=100, pinned=set(), protect_s=600.0, now=wall_now + 5.0, force=False
                )
                self.assertEqual((r2, left2), (0, -1))
            finally:
                st_clean = revisitpack._stores.pop(os.path.abspath(td), None)
                if st_clean is not None:
                    st_clean._close_writer()

    def test_live_prune_skips_when_lock_held(self):
        with tempfile.TemporaryDirectory() as td:
            lock_path = os.path.join(td, "revisit", revisitpack.SUBDIR, ".live_prune.lock")
            fd = revisitpack._try_lock_file(lock_path)
            self.assertIsNotNone(fd)
            try:
                removed, left = revisitpack.live_prune(td, max_bytes=100, pinned=set(), force=True)
                self.assertEqual((removed, left), (0, -1))
            finally:
                revisitpack._unlock_file(fd)

    def _packs(self, td, keys, size=2048):
        """A pack per key (written by this process), then a last one; all but the last made an hour old."""
        st = revisitpack.store_for(td)
        self.addCleanup(self._drop, td)
        with mock.patch.object(revisitpack, "PACK_BYTES", 512):
            for i, k in enumerate((*keys, "e" * 40)):
                st.put("far", k, os.urandom(size))
        packs, _ = revisitpack.list_packs(td)
        old = time.time() - 3600.0
        head = st.w.pack.name
        for name, _sz, _mt in packs:
            if name != head:
                for suf in (revisitpack.PACK_SUFFIX, revisitpack.INDEX_SUFFIX):
                    os.utime(os.path.join(st.dir, name + suf), (old, old))
        return st

    @staticmethod
    def _drop(td):
        st = revisitpack._stores.pop(os.path.abspath(td), None)
        if st is not None:
            st._close_writer()
            for p in st.packs.values():
                p.close()

    def _tmp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return td.name

    def test_a_full_pack_starts_the_prune(self):
        """Mid-session: the pack that follows a full one has the oldest idle ones removed, in the background."""
        import revisit
        import threading
        td = self._tmp()
        st = self._packs(td, ("a" * 40, "b" * 40))
        st._pruning, st._last_prune = False, -1e18
        done = threading.Event()

        def bg(store):
            self.bg(store)
            done.set()
        with mock.patch.object(revisitpack.Store, "_bg_live_prune", bg), \
                mock.patch.object(revisitpack, "PACK_BYTES", 512), mock.patch.object(revisit, "MAX_MB", 0.0001):
            st.put("far", "f" * 40, b"new")
            self.assertTrue(done.wait(20))
        self.assertFalse(st._pruning)
        self.assertEqual([st.has("far", k * 40) for k in "abef"], [False, False, True, True])

    def test_saved_areas_unknown_removes_nothing(self):
        """The saved areas' lists cannot be read (pinned None): no pack goes, a saved area's may be in any."""
        import areas
        td = self._tmp()
        st = self._packs(td, ("a" * 40, "b" * 40))
        with mock.patch.object(areas, "pinned_world", side_effect=PermissionError("held")), \
                self.assertLogs("earthd.revisitpack", "WARNING"):
            self.assertEqual(revisitpack.live_prune(td, max_bytes=100, force=True), (0, -1))
        self.assertIsNotNone(st.get("far", "a" * 40))
        self.assertIsNotNone(st.get("far", "b" * 40))
        self.assertGreater(revisitpack.live_prune(td, max_bytes=100, force=True)[0], 0, "no saved areas: cut back")

    def test_one_unreadable_area_list_is_an_error_when_strict(self):
        import areas
        td = self._tmp()
        self.assertEqual(areas.pinned_world(td, strict=True), set())
        os.makedirs(os.path.join(td, areas.SUBDIR, "x.world"))      # (opening a folder: an OSError on every system)
        self.assertEqual(areas.pinned_world(td), set())
        with self.assertRaises(OSError):
            areas.pinned_world(td, strict=True)

    def test_mostly_pinned_pack_is_not_written_again(self):
        td = self._tmp()
        self._packs(td, ("a" * 40, "b" * 40))
        before = {n for n, _s, _m in revisitpack.list_packs(td)[0]}
        removed, _left = revisitpack.live_prune(td, max_bytes=100, pinned={"a" * 40}, force=True)
        after = {n for n, _s, _m in revisitpack.list_packs(td)[0]}
        self.assertEqual(removed, 1)
        self.assertLess(after, before, "the saved area's pack stays as it is: no copy in a new one")
        self.assertEqual(len(after), 2)

    def test_own_finished_pack_removed_is_a_miss(self):
        td = self._tmp()
        st = self._packs(td, ("b" * 40,))
        self.assertTrue(st.has("far", "b" * 40))
        self.assertEqual(revisitpack.live_prune(td, max_bytes=100, pinned=(), force=True)[0], 1)
        self.assertFalse(st.has("far", "b" * 40), "its item is gone: has() must not say it is kept")
        self.assertIsNone(st.get("far", "b" * 40))
        self.assertTrue(st.has("far", "e" * 40))

    def test_idle_writer_whose_pack_was_removed_starts_another(self):
        td = self._tmp()
        st = self._packs(td, ())
        self.assertTrue(revisitpack.remove_pack(td, st.w.pack.name))    # (another process's live_prune)
        st.refresh(force=True)
        self.assertFalse(st.has("far", "e" * 40))
        st.put("far", "f" * 40, b"new")
        self.assertEqual(st.get("far", "f" * 40), b"new")
        self.assertEqual(len(revisitpack.list_packs(td)[0]), 1)

    def test_clock_set_back_does_not_hold_the_prune(self):
        td = self._tmp()
        self._packs(td, ("a" * 40,))
        now = time.time()
        revisitpack.live_prune(td, max_bytes=1e9, pinned=(), now=now + 86400.0)
        self.assertNotEqual(revisitpack.live_prune(td, max_bytes=1e9, pinned=(), now=now), (0, -1))



if __name__ == "__main__":
    unittest.main()
