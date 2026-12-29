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


class RowsNearTest(unittest.TestCase):
    def test_as_the_test_of_each_row(self):
        """rows_near: a box touching the padded edge to the last bit is in, an unknown (NaN) one too, in row order."""
        x0, y0, x1, y1 = box = (0.0, 0.0, 100.0, 50.0)
        p, inf = 30.0, np.inf
        b = np.array([[200.0, 0.0, 210.0, 5.0], [x1 + p, 0.0, 300.0, 5.0],
                      [np.nextafter(x1 + p, inf), 0.0, 300.0, 5.0],
                      [-50.0, 0.0, x0 - p, 5.0], [-50.0, 0.0, np.nextafter(x0 - p, -inf), 5.0], [0.0, y1 + p, 1.0, 90.0],
                      [0.0, -90.0, 1.0, y0 - p], [np.nan] * 4, [inf, inf, -inf, -inf], [1.0, 1.0, 2.0, 2.0],
                      [90.0, 40.0, 400.0, 400.0], [-400.0, -400.0, 5.0, 5.0], [0.0, 90.0, 1.0, 95.0],
                      [0.0, -95.0, 1.0, -90.0]])
        old = [i for i, r in enumerate(b) if not (r[2] < x0 - p or r[0] > x1 + p or r[3] < y0 - p or r[1] > y1 + p)]
        self.assertEqual(mapgeom.rows_near(b, box, p), old)
        self.assertEqual(old, [1, 3, 5, 6, 7, 9, 10, 11])
        self.assertEqual(mapgeom.rows_near(b, box, p, np.arange(len(b)) == 2), sorted(old + [2]))
        self.assertEqual(mapgeom.rows_near(np.zeros((0, 4)), box, p), [])


if __name__ == "__main__":
    unittest.main()
