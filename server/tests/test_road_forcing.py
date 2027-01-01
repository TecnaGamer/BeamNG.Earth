"""Hourly snow records and road weather at the native boundary."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import snow


class RoadForcing(unittest.TestCase):
    def setUp(self):
        self.ef = snow._forcing_native()
        self.assertEqual(self.ef.ROAD_FORCING_ABI, 1)

    def test_filtered_times_keep_measurement_indices(self):
        hourly = dict(time=(-1, None, 0, 3600), temperature_2m=(True, -1.125, 1.125),
                      cloud_cover=range(3))
        rows, times, z, offset = snow.records(dict(hourly=hourly, utc_offset_seconds=3600))
        self.assertEqual((times, z, offset), ([-1, 0, 3600], 0, 3600))
        self.assertEqual(rows[:, snow.F["F_T2M"]].tolist(), [snow.MISSING, -112, 112])
        self.assertEqual(rows[:, snow.F["F_HOUR"]].tolist(), [0, 1, 2])
        self.assertEqual(rows[:, snow.F["F_MONTH"]].tolist(), [12, 1, 1])
        self.assertEqual(rows[:, snow.F["F_CLOUD"]].tolist(), [0, 1, 2])

    def test_request_padding(self):
        self.assertEqual(self.ef.snow_request_hours(24, 6, True), (26, 7))
        self.assertEqual(self.ef.snow_request_hours(24, 6, False), (24, 6))

    def test_paired_window(self):
        stamps = list(range(-4 * 3600, 4 * 3600, 3600))
        rows, *_ = snow.records(dict(hourly=dict(time=stamps, temperature_2m=[0] * 8,
                                                 precipitation=[0] * 8)))
        check = self.ef.snow_forcing_window
        self.assertEqual(check(stamps, rows, 0, True, 2, 2, True), (1, 7))
        with self.assertRaises(ValueError):
            check(stamps, rows[:-1], 0, True, 2, 2, True)
        stamps[1] += 1
        with self.assertRaisesRegex(OSError, "missing hourly temperature or precipitation"):
            check(stamps, rows, 0, True, 2, 2, True)

    def test_old_binding_fails_before_provider(self):
        fetch = Mock()
        service = snow.Service(fetch=fetch, winter=False)
        with patch.object(self.ef, "ROAD_FORCING_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                service.forcing(46., 10., now=0)
        fetch.assert_not_called()
        self.assertFalse(service.inflight)
        self.assertFalse(service.cache)
