"""tools/tunnelscan.py: the built sections of one mapped part are ordered by section number (tq267).

Two cells can build the same section of a part (one part clipped differently in two cells), so two entries can share
(n, fid). A plain sorted() over the entry tuples then compares the Spec and the numpy arrays and raises, and the scan
stops (Codex r259x could not measure I-395 for this reason)."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
import tunnelscan  # noqa: E402


class _Spec:
    """A road spec without an order (like roads.Spec)."""
    cls = "primary"


def _sec(n, fid, spec, x0, is_open):
    xy = np.array([[x0, 0.0], [x0 + 10.0, 0.0]])
    return (n, fid, spec, xy, np.array([5.0, 5.5]), is_open)


class SectionOrderTest(unittest.TestCase):
    def test_tied_sections_do_not_raise_and_keep_their_order(self):
        sp = _Spec()
        secs = [_sec(2, "p#2", sp, 20.0, False), _sec(1, "p#1", sp, 0.0, False), _sec(1, "p#1", sp, 0.5, False)]
        with self.assertRaises((ValueError, TypeError)):
            sorted(secs)                      # the old ordering
        got = tunnelscan._by_section(secs)
        self.assertEqual([(q[0], q[1]) for q in got], [(1, "p#1"), (1, "p#1"), (2, "p#2")])
        self.assertEqual([float(q[3][0, 0]) for q in got], [0.0, 0.5, 20.0])     # ties: as built (stable)

    def test_closed_before_open_on_a_tie(self):
        sp = _Spec()
        got = tunnelscan._by_section([_sec(3, "p#3", sp, 1.0, True), _sec(3, "p#3", sp, 2.0, False)])
        self.assertEqual([q[5] for q in got], [False, True])

    def test_no_ties_match_the_old_order(self):
        sp = _Spec()
        secs = [_sec(4, "p#4", sp, 0.0, True), _sec(0, "p#0", sp, 0.0, False), _sec(2, "p#2", sp, 0.0, False)]
        self.assertEqual([q[0] for q in tunnelscan._by_section(secs)], [0, 2, 4])

    def test_missing_part_is_empty(self):
        self.assertEqual(tunnelscan._by_section([]), [])


if __name__ == "__main__":
    unittest.main()
