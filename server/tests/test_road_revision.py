"""Revision identities for live and synthetic road weather."""
from pathlib import Path
from types import SimpleNamespace
import hashlib
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard
import numpy as np
import fast
import roadstate
import snow


class RoadRevision(unittest.TestCase):
    def setUp(self):
        self.ef = fast.snow_clock()
        self.assertEqual(self.ef.ROAD_REVISION_ABI, 1)

    def test_future_rows_and_storage_order(self):
        cell = (-34.125, 10.)
        a = np.arange(3 * snow.NF, dtype=np.int32).reshape(3, snow.NF)
        for rows in (a, a[::-1], np.asfortranarray(a), a.astype(">i4")):
            svc = SimpleNamespace(forcing=lambda *args, **kw: (rows, [-3600, 0, 3600], 6, *cell))
            state = roadstate.RoadState(svc, None, field="")
            with patch.object(snow, "regime_lookup", return_value=(2, False)):
                result = state._forcing(cell, 3599)
                self.assertIs(result[0], rows)
                self.assertFalse(result[-1])
                digest = hashlib.sha256(rows.astype("<i4", copy=False).tobytes()).digest()
                self.assertEqual(result[5], (0, 1, digest, 6, -3412, 2))
                rows[-1, -1] += 1
                self.assertNotEqual(state._forcing(cell, 3599)[5], result[5])

    def test_retry_measured_from_failure_and_scoped_to_hour(self):
        fetch = Mock(side_effect=OSError("no forecast"))
        clock = Mock(side_effect=[0., 4., 33.9, 34., 40., 41., 42.])
        state = roadstate.RoadState(SimpleNamespace(forcing=fetch), None, field="", clock=clock)
        for now, count in ((-1, 1), (-1, 1), (-1, 2), (0, 3)):
            self.assertIsNone(state._forcing((0., 0.), now))
            self.assertEqual(fetch.call_count, count)
        self.assertEqual(state.fail_at, {((0., 0.), -1): 70., ((0., 0.), 0): 72.})

    def test_missing_reference(self):
        self.assertEqual(self.ef.road_reference(float("nan"), True), (0, False))
        self.assertEqual(self.ef.road_reference(2001.5, False), (2002, False))

    def test_abi_checked_before_io(self):
        fetch, sample = Mock(), Mock()
        state = roadstate.RoadState(SimpleNamespace(forcing=fetch), None, field="", sample=sample)
        with patch.object(self.ef, "ROAD_REVISION_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                state._forcing((0., 0.), 0)
            with self.assertRaises(fast.NativeMissing):
                state.reference((0., 0.))
        fetch.assert_not_called()
        sample.assert_not_called()
