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


if __name__ == "__main__":
    unittest.main()
