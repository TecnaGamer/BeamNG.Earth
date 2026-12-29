"""The crossings asked only of the lines whose box meets give what asking all of them gave (grading.bridge_lifts,
railways.true_crossers)."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading  # noqa: E402
import railways  # noqa: E402
import roads  # noqa: E402

CLASSES = ("motorway", "residential", "service", "primary", None)


def town(rng, n):
    """n random lines within 600 m, some that end on the axis, some that only touch another's box."""
    out = []
    for k in range(n):
        a = rng.uniform(-600, 600, 2)
        if k % 5 == 0:
            a[1] = 0.0
        out.append(np.vstack([a, a + np.cumsum(rng.uniform(-60, 60, (int(rng.integers(1, 9)), 2)), axis=0)]))
    return out


class CrossingsNear(unittest.TestCase):
    def test_bridge_lifts(self):
        rng = np.random.default_rng(5)
        found = 0
        for k in range(80):
            x = np.linspace(-300, 300, 61)
            chain = [np.c_[x[i:i + 21], 4.0 * np.sin(x[i:i + 21] / 90.0)] for i in (0, 20, 40)]
            ground, rails = town(rng, 60), town(rng, 6) if k % 2 else []
            classes = [CLASSES[i % len(CLASSES)] for i in range(len(ground))]

            def z_at(p):
                return 10.0 + 0.004 * np.asarray(p)[:, 0]
            for kw in ({}, {"half": 5.0}, {"half": 5.0, "classes": classes}, {"classes": classes},
                       {"under_z": lambda p: z_at(p) + 0.5, "half": 5.0, "classes": classes}):
                def lifts():
                    return repr(grading.bridge_lifts(chain[k % 3], chain, ground, z_at, chain=chain, rail_lines=rails, **kw))
                got = lifts()
                with mock.patch.object(grading, "_boxes_meet", lambda boxes, lo, hi: np.ones(len(boxes), bool)):
                    self.assertEqual(got, lifts(), (k, sorted(kw)))
                found += got != "[]"
        self.assertGreater(found, 100)

    def test_true_crossers(self):
        rng = np.random.default_rng(6)
        crossed = 0
        for k in range(40):
            track = np.c_[np.linspace(-500, 500, 251), 20.0 * np.sin(np.linspace(-3, 3, 251))]
            cr = [(ln, 3.0) for ln in town(rng, 40)] + [(np.zeros((1, 2)), 3.0), (track + [0.0, 0.5], 4.0)]
            along = railways.street_along([track], cr)
            want = [i for i, (ln, _hw) in enumerate(cr)
                    if len(ln) >= 2 and (roads._crossings([track], [ln]) or along[i] is not None)]
            got = [next(i for i, c in enumerate(cr) if c[0] is ln) for ln, _hw in railways.true_crossers([track], cr)]
            self.assertEqual(got, want, k)
            crossed += len(want)
        self.assertGreater(crossed, 100)


if __name__ == "__main__":
    unittest.main()
