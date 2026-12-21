"""New Zealand outline corrections (nzoutlines.py)."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mapgeom  # noqa: E402
import nzoutlines  # noqa: E402


class ApplyTest(unittest.TestCase):
    def layer(self, records):
        """One square per record, 10 m a side, in lonlat and metres."""
        n = len(records)
        square = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]])
        en = np.concatenate([square + [20.0 * i, 0.0] for i in range(n)])
        lonlat = np.array([176.557, -39.995]) + en / nzoutlines.M_PER_DEG
        step = np.arange(n + 1, dtype=np.int64)
        return mapgeom.Features("buildings", np.array([str(i) for i in range(n)]), np.full(n, mapgeom.POLYGON, np.uint8),
                                step, step.copy(), step * 5, lonlat, en, None, None,
                                {"src_record": np.array(records), "cx": np.full(n, 176.557), "cy": np.full(n, -39.995)},
                                {})

    def test_only_listed_records_move_and_by_their_own_offset(self):
        rec, (east, north) = next(iter(nzoutlines.MOVES.items()))
        f = self.layer([rec, "w1@1"])
        en, lonlat = f.en.copy(), f.lonlat.copy()
        out = nzoutlines.apply(f)
        np.testing.assert_allclose(out.en[:5], en[:5] + [east, north])
        np.testing.assert_allclose(out.lonlat[:5], lonlat[:5] + np.array([east, north]) / nzoutlines.M_PER_DEG)
        np.testing.assert_allclose(out.en[5:], en[5:])
        self.assertAlmostEqual(out.attrs["cx"][0], 176.557 + east / nzoutlines.M_PER_DEG[0])
        self.assertAlmostEqual(out.attrs["cy"][0], -39.995 + north / nzoutlines.M_PER_DEG[1])
        self.assertEqual(out.attrs["cx"][1], 176.557)

    def test_a_way_edited_since_is_left_alone(self):
        rec = next(iter(nzoutlines.MOVES))
        newer = rec.split("@")[0] + "@999"
        f = self.layer([newer])
        before = f.en.copy()
        np.testing.assert_allclose(nzoutlines.apply(f).en, before)


if __name__ == "__main__":
    unittest.main()
