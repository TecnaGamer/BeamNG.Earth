"""Shared presentation of a road tick, separate from weather and publication."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402
import roadstate  # noqa: E402


class DisplayTest(unittest.TestCase):
    def setUp(self):
        self.ef = roadstate._ef()
        self.n = self.ef.ROADSTATE_NL

    def test_ordinary_holds_veto_a_jump(self):
        a, b, c, d = [(x, 0) for x in range(4)]
        order, mask = self.ef.roadstate_coverage(
            [(True, [a, b, c]), (False, [a])], [(True, [b, d]), (False, [c])])
        self.assertEqual(order, [a, b, c, d])
        self.assertEqual(mask, [False, True, False, False])

    def test_clock_changes_only_shown_levels(self):
        tile = (1, 1)
        release = self.ef.roadstate_delay_s(*tile, 1200)
        self.assertGreater(release, 0)
        zero, target = [0] * self.n, [3] * self.n
        samples = ([tile], [(zero, target, 7)], [0], [0], None)
        for second, shown in [(release - 1, zero), (release, [1] * self.n)]:
            plan = self.ef.RoadDisplay([tile], [False], second, False, 1200, samples)
            rows, changed, _ = plan.advance([zero], [tile], 1, 0)
            self.assertEqual(rows, [(shown, target, 7)])
            self.assertEqual(changed, [tile] if second == release else [])

    def test_incomplete_and_expired_differ(self):
        tile = (1, 2)
        zero, old = [0] * self.n, [2] * self.n
        for samples, expected in [(([tile], [], [0], [0], None), ([None], [], 7)),
                                  (None, ([(zero, zero, 0)], [tile], 7))]:
            plan = self.ef.RoadDisplay([tile], [True], 0, False, 1200, samples)
            self.assertEqual(plan.advance([old], [], 0, 7), expected)
            with self.assertRaisesRegex(ValueError, "roadstate_ease"):
                plan.advance([[]], [], 0, 7)

    def test_tick_requires_current_binding(self):
        state = roadstate.RoadState(type("Service", (), {})(), None)
        with patch.object(self.ef, "ROAD_DISPLAY_ABI", 0), self.assertRaises(fast.NativeMissing):
            state.tick({}, set(), 0, {})
        self.assertEqual(state.stats["ticks"], 0)
