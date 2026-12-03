"""earthfast.lines_covered. (The tests of grading.underpass_offsets, the old dips of roads under overpasses, went
with it: grade3d is the only height solve, a604f2d52, #116.)"""
import os
import sys
from unittest import TestCase

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


class CoveredTest(TestCase):
    """earthfast.lines_covered: a bridge piece lying along a longer one of its group (a deck clipped at one cell's box
    beside the whole deck from the next: grading._lower_underpasses drops it before joining chains, #1020)."""

    def test_a_clipped_copy_is_covered_and_nothing_else(self):
        import fast
        fast.require(175, "lines_covered")
        lines = [[(0.0, 0.0), (0.0, 38.0)],              # the whole deck
                 [(0.1, 38.0), (0.1, 12.0)],             # its copy clipped at a cell's box, the other way round
                 [(10.0, 0.0), (10.0, 30.0)],            # the other carriageway's deck
                 [(0.0, 5.0), (0.0, 20.0)],              # a railway's deck along it: another group
                 [(0.0, 30.0), (0.0, 50.0)]]             # going on past its end: not along it
        xy = np.array([p for ln in lines for p in ln], np.float64)
        starts = np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
        got = fast._ef.lines_covered(xy, starts, np.array([0, 0, 0, 1, 0], np.int64), 0.75)
        self.assertEqual(got.tolist(), [False, True, False, False, False])

    def test_two_equal_copies_keep_one(self):
        import fast
        xy = np.array([(0.0, 0.0), (0.0, 20.0), (0.0, 0.0), (0.0, 20.0)], np.float64)
        got = fast._ef.lines_covered(xy, np.array([0, 2, 4], np.int64), np.zeros(2, np.int64), 0.75)
        self.assertEqual(got.tolist(), [False, True])
