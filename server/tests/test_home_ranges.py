"""A road's ranges mapped once from its home cell are found again by value, and never for another copy of the layer."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mapgeom  # noqa: E402
import roads  # noqa: E402


class HomeRanges(unittest.TestCase):
    def test_equal_ranges_are_mapped_once_and_other_inputs_again(self):
        x = np.linspace(139.60, 139.64, 41)
        ring, longer = np.c_[x, np.full(41, 35.44)], np.c_[np.linspace(139.60, 139.66, 61), np.full(61, 35.44)]

        def one(r):
            return mapgeom.Features("roads", np.array(["a"]), np.array([mapgeom.LINE]), np.array([0, 1]), np.array([0, 1]),
                                    np.array([0, len(r)]), r)
        f, home, calls, real = one(ring), one(longer), [], roads.map_ranges
        rngs = [(0.2, 0.3, "bridge")]
        with mock.patch.object(roads, "map_ranges", lambda *a, **k: (calls.append(1), real(*a, **k))[1]):
            first = roads.home_ranges(f, 0, home, 0, list(rngs))
            self.assertNotEqual(first, rngs)
            first.append("the caller's own list")
            again = roads.home_ranges(f, 0, home, 0, list(rngs))
            self.assertEqual((len(calls), again), (1, first[:-1]))
            other = roads.home_ranges(f, 0, home, 0, [(0.2, 0.4, "bridge")])
            self.assertEqual((len(calls), other), (2, real(longer, ring, [(0.2, 0.4, "bridge")])))
            # (another copy of the home layer: its own ranges, though its id can be the old one's)
            shifted = one(longer[5:])
            got = roads.home_ranges(f, 0, shifted, 0, [(0.2, 0.4, "bridge")])
            self.assertEqual((len(calls), got), (3, real(longer[5:], ring, [(0.2, 0.4, "bridge")])))


if __name__ == "__main__":
    unittest.main()
