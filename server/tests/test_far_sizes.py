"""Independent ceiling and texture budget witnesses from the pre-port build."""
import os
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import farpvs as pv  # noqa: E402
import fast  # noqa: E402


class FarSizesTest(unittest.TestCase):
    def test_region_matches_numpy(self):
        r = pv.Rings.__new__(pv.Rings)
        a = np.arange(144, dtype=np.float32).reshape(12, 12)
        for hi in (a, a.T, a[::-1, ::-1], np.repeat(a, 2, axis=1)[:, ::2]):
            r.rings = [(a, hi, -600., -600., 100.), (a, hi + 200., -1200., -1200., 200.)]
            self.assertEqual(r.region_top(0., 0., 100.), float(hi[5:8, 5:8].max()))
            self.assertEqual(r.region_top(0., 0., 600.), float(hi[3:10, 3:10].max()) + 200.)
            self.assertIsNone(r.region_top(0., 0., 1200.))
            self.assertEqual(r.region_top(-600., -600., 0.), float(hi[0, 0]))
        with self.assertRaises(ValueError):
            r.region_top(float("nan"), 0., 1.)

    def test_ridge_and_cache(self):
        import test_farpvs as t
        frame = t.geodesy.EnuFrame(t.LAT, t.LON)
        s, _ = t.make_set(t.RidgeDem(frame))
        rows = [(i, (x, -2000., x + 4000., 2000.), 4, 4000., 512, 2048)
                for i, x in enumerate((16000., -20000., 6000., 0.))]
        # Pinned dev 01cac2f45, default slope, PVS and distance rules.
        self.assertEqual(s.tex_px_many(rows), [128, 256, 2048, 2048])
        with patch.object(s, "_kernel", side_effect=AssertionError):
            self.assertEqual(s.tex_px_many(rows[::-1]), [2048, 2048, 256, 128])
            self.assertEqual([s.hidden(*row[:3]) for row in rows], [True, False, False, False])

    def test_stale_sizing_module(self):
        with patch.object(fast._ef, "FAR_SIZING_ABI", 2):
            with self.assertRaisesRegex(fast.NativeMissing, "FAR_SIZING_ABI"):
                pv.require_sizing()
