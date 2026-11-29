"""mapgeom.py: the map features' geometry helpers."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mapgeom  # noqa: E402
class DropHugeTest(unittest.TestCase):
    """GitHub #413: an OpenStreetMap "building" of 15.8 km2 roofed a whole city."""

    def test_city_sized_footprint_collapsed(self):
        def sq(x0, y0, s):
            k = 1 / 111320.0
            return np.array([[x0, y0], [x0 + s * k, y0], [x0 + s * k, y0 + s * k], [x0, y0 + s * k], [x0, y0]])
        ll = np.concatenate([sq(0, 0, 3000), sq(0.1, 0.1, 20)])
        f = mapgeom.Features("buildings", np.array(["a", "b"]), np.array([3, 3], np.uint8), np.array([0, 1, 2]),
                             np.array([0, 1, 2]), np.array([0, 5, 10]), ll)
        g = mapgeom.drop_huge(f, 2.0e6)
        self.assertEqual(float(np.ptp(g.lonlat[0:5], 0).max()), 0.0)     # (no area: every reader leaves it out)
        self.assertTrue((np.ptp(g.lonlat[5:10], 0) > 0).all())
        self.assertGreater(float(np.ptp(f.lonlat[0:5], 0).max()), 0.0)  # (f itself unchanged)
        self.assertIs(mapgeom.drop_huge(g, 2.0e6), g)


class SimplifyRingsTest(unittest.TestCase):
    """mapgeom.simplify_polygon_parts: the same rows with the native ring kernel (earthfast 670) and without it."""

    def parts(self):
        def square(x, y, s, per_side):
            out = []
            for (dx, dy) in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                for i in range(per_side):
                    t = i / per_side
                    out.append([x + s * (dx * t if dx else 0) + s * (dy * t if dy else 0) * 0,
                                y + s * (dy * t if dy else 0)])
            out.append(out[0][:])
            return np.array(out, np.float64)
        # (a square drawn with points on its sides; a second, small part)
        return [[square(0.0, 0.0, 0.01, 4)], [square(0.05, 0.05, 0.002, 3)],
                [np.array([[0.0, 0.0], [0.01, 0.0], [0.01, 0.01], [0.0, 0.0]], np.float64)]]

    def run_with(self, kernel, tol):
        """The function's answer with `kernel` as the native one (None: the Python loop)."""
        seen, kept = mapgeom._SIMPLIFY_SEEN, mapgeom._SIMPLIFY
        mapgeom._SIMPLIFY_SEEN, mapgeom._SIMPLIFY = True, kernel
        try:
            return mapgeom.simplify_polygon_parts(self.parts(), tol)
        finally:
            mapgeom._SIMPLIFY_SEEN, mapgeom._SIMPLIFY = seen, kept

    def test_the_native_kernel_gives_the_python_rows(self):
        kernel = mapgeom._simplify_kernel()
        if kernel is None:
            self.skipTest("this earthfast build has no simplify_rings (before 670)")
        for tol in (0.0, 1e-4, 5e-4):
            want = self.run_with(None, tol)
            got = self.run_with(kernel, tol)
            self.assertEqual([len(p) for p in got], [len(p) for p in want])
            for part_w, part_g in zip(want, got):
                for ring_w, ring_g in zip(part_w, part_g):
                    self.assertEqual(ring_g.dtype, np.float64)
                    self.assertTrue(np.array_equal(ring_w, ring_g), f"tol {tol}: rows differ")

    def test_the_python_loop_still_answers_without_it(self):
        got = self.run_with(None, 1e-4)
        self.assertEqual([len(p) for p in got], [1, 1, 1])
        self.assertEqual(got[2][0].shape, (4, 2), "a ring of four rows is kept whole")


if __name__ == "__main__":
    unittest.main()
