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

    def test_first_outer_at_exact_threshold_and_one_ulp_below(self):
        import dnp
        # Choose a ring longer than the pairwise sum's 128-term block.
        rng = np.random.default_rng(23)
        ll = rng.uniform(-.02, .02, (130, 2)) + [-76., 39.]
        ll[-1] = ll[0]
        f = mapgeom.build("buildings", np.array(["a"]), [(mapgeom.POLYGON, [[ll, ll[:3]], [ll[:5]]])])
        f.en = f.lonlat * 2
        mean = np.add.reduceat(ll[:, 1], [0])[0] / len(ll)
        x = ll[:, 0] * (dnp.cos(np.radians(mean)) * 111320.)
        y = ll[:, 1] * 110540.
        area = .5 * abs(np.add.reduceat(x * np.roll(y, -1) - y * np.roll(x, -1), [0])[0])
        self.assertIs(mapgeom.drop_huge(f, area), f)
        g = mapgeom.drop_huge(f, np.nextafter(area, -np.inf))
        self.assertTrue(np.all(g.lonlat == f.lonlat[0]))
        self.assertTrue(np.all(g.en == f.en[0]))
        self.assertIs(g.attrs, f.attrs)
        self.assertFalse(np.shares_memory(f.lonlat, g.lonlat))


class TakeTest(unittest.TestCase):
    def test_empty_parts_and_nonstandard_local_columns_keep_their_shape(self):
        ll = np.arange(20., dtype=np.float64).reshape(10, 2)
        f = mapgeom.build("roads", np.array(list("abcd")), [
            (mapgeom.LINE, [[ll[:2]]]), (mapgeom.LINE, []), (mapgeom.LINE, [[ll[2:7]]]),
            (mapgeom.LINE, [[ll[7:]]])])
        f.rules["speed"] = mapgeom.RuleTable(np.array([3, 2, 3, 0], np.int32),
                                            np.arange(4), np.zeros(4), np.ones(4))
        for en in (ll, ll.astype(np.float32)[:, ::-1], ll.astype(">f8")):
            with self.subTest(dtype=en.dtype):
                f.en = en
                g = mapgeom.take(f, [True, True, False, True])
                self.assertEqual(g.part_off.tolist(), [0, 1, 1, 2])
                self.assertEqual(g.coord_off.tolist(), [0, 2, 5])
                self.assertEqual(g.en.dtype, en.dtype)
                self.assertEqual(g.en.tobytes(), en[[0, 1, 7, 8, 9]].tobytes())
                self.assertFalse(np.shares_memory(g.en, f.en))
                self.assertEqual(g.rules["speed"].feature.tolist(), [2, 2, 0])
                self.assertEqual(g.rules["speed"].value.tolist(), [0, 2, 3])


if __name__ == "__main__":
    unittest.main()
