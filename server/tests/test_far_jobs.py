"""Live texture scheduling shares worker slots with new terrain."""
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import earthd  # noqa: E402
import farfield  # noqa: E402
import fast  # noqa: E402


class JobSnapshots(unittest.TestCase):
    def setUp(self):
        self.far = earthd.msgs.FarState(earthd._far_cfg())
        self.t = farfield.Tile(4, 0, 0)

    def set_jobs(self, rows):
        self.far.set_inflight({(aid, self.t.key): (f, self.t) for aid, f in rows})

    def test_observe_one_snapshot_without_holding_the_state(self):
        replacement = Mock()

        def poll():
            self.assertTrue(self.far.has_inflight())
            self.set_jobs([(1, replacement)])
            return True

        self.set_jobs([(1, NS(done=poll)), (2, NS(done=lambda: False))])
        self.assertEqual(self.far.busy(), 1)
        self.assertEqual(self.far.futures(), [replacement])
        replacement.done.assert_not_called()

    def test_commit_then_shutdown(self):
        calls = []
        rows = [(a, NS(cancel=lambda a=a: calls.append(a))) for a in (2, None, 3, 1)]
        self.set_jobs(rows)
        self.far.cancel(except_aid=3)
        self.assertEqual(calls, [2, None, 1])
        calls.clear()
        self.far.cancel()
        self.assertEqual(calls, [2, None, 3, 1])
        self.assertEqual(self.far.futures(), [f for _, f in rows])

    def test_cancel_exception_stops_before_next_waiter(self):
        later = Mock()
        self.set_jobs([(2, NS(cancel=Mock(side_effect=ValueError("cancel")))), (1, later)])
        with self.assertRaisesRegex(ValueError, "cancel"):
            self.far.cancel()
        later.cancel.assert_not_called()


class LiveSlots(unittest.TestCase):
    def test_capacity_and_remaining_workers(self):
        for boost in (1, 2, 4):
            for slots in range(4):
                for busy in range(14):
                    want = ("full" if busy >= slots * boost else
                            "check" if boost > 1 and busy >= slots else "reserved")
                    self.assertEqual(earthd.msgs.retex_admission(busy, slots, boost), want)
                    for builds in range(9):
                        self.assertEqual(earthd.msgs.retex_room(builds, busy, 8), builds + busy < 8)

    def test_poll_only_for_borrowed_map_slots(self):
        far = NS(busy=Mock(return_value=2))
        s = NS(_retex_timer=None, loop=NS(is_closed=lambda: False), connections=[NS(far=far)],
               map_on=lambda: True, retex_todo={1}, retex_busy=0, retex_inflight=1,
               far_limit=Mock(return_value=3), _retex_next=0., _retex_pick=Mock(return_value=None))
        with patch.object(earthd, "MAP_RETEX_BOOST", 4):
            for s.retex_busy in (0, 1, 4):
                earthd.Server._retex_pump(s)
        far.busy.assert_called_once_with()
        s.far_limit.assert_called_once_with()
        s._retex_pick.assert_called_once_with()

    def test_rate_and_refused_backoff(self):
        for n in range(1, 35):
            self.assertEqual(earthd.msgs.retex_retry(n, 0.5, 300000.), min(300000., 0.5 * 2 ** min(n - 1, 16)))
        for rate in (0.123, 1., 13., 1e6):
            self.assertEqual(earthd.msgs.retex_next(13., rate, 4), 13. + 1. / (rate * 4))
        with self.assertRaises(ZeroDivisionError):
            earthd.msgs.retex_next(1., 0., 4)

    def test_named_interface_is_required(self):
        earthd.require_far_jobs()
        with patch.object(earthd.msgs, "FAR_JOBS_ABI", 2), self.assertRaises(fast.NativeMissing):
            earthd.require_far_jobs()
