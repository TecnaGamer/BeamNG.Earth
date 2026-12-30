"""server/beaches.py's sand_points in Rust against the Python it replaced (beaches_reference.py): the same flags on
seeded coasts of 10 m land cover pixels."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import beaches  # noqa: E402
import beaches_reference as ref  # noqa: E402
from portcompare import Reached, answer  # noqa: E402

CODES = np.array([10, 20, 30, 30, 40, 50, 60, 60, 60, 80], np.uint8)


def coast(rng, n):
    """(classes, sample) of n points on a raster: a shore, ponds and speckle."""
    size = 60
    raster = CODES[rng.integers(0, len(CODES) - 1, (size, size))]
    j, i = np.mgrid[0:size, 0:size]
    raster[j < 20 + 6 * np.sin(i / 7.0 + rng.uniform(0, 6))] = 80
    for _ in range(int(rng.integers(0, 5))):
        cx, cy, r = rng.uniform(0, size, 3) * [1, 1, 0.1]
        raster[(i - cx) ** 2 + (j - cy) ** 2 < r * r] = 80
    xy = rng.uniform(0, size * 10.0, (n, 2))

    def at(x, y):
        return raster[np.clip((y // 10).astype(np.int64), 0, size - 1), np.clip((x // 10).astype(np.int64), 0, size - 1)]
    return at(xy[:, 0], xy[:, 1]), lambda idx, dx, dy: at(xy[idx, 0] + dx, xy[idx, 1] + dy)


class BeachesPort(unittest.TestCase):
    def test_sand_points(self):
        rng = np.random.default_rng(601)
        sand = dry = 0
        with Reached(beaches) as names:
            for case in range(300):
                n = (0, 1, 2)[case] if case < 3 else int(rng.integers(1, 400))
                classes, sample = coast(rng, n)
                if case % 5 == 0:           # (other dtypes than the land cover's own, one with NaN)
                    classes = classes.astype((np.int32, np.int64, np.float64)[case % 3])
                    if classes.dtype == np.float64 and n:
                        classes[::7] = np.nan
                want = ref.sand_points(classes, sample)
                self.assertEqual(answer(ref.sand_points, classes, sample), answer(beaches.sand_points, classes, sample),
                                 case)
                sand += int(want.sum())
                dry += int((~want & ((classes == 60) | (classes == 30))).sum())
        self.assertIn("sand_points", names)
        self.assertGreater(sand, 1000)
        self.assertGreater(dry, 1000)

    def test_one_kind_of_land(self):
        for code in (10, 30, 60, 80):
            classes = np.full(9, code, np.uint8)
            for around in (30, 60, 80):
                def sample(idx, dx, dy):
                    return np.full(len(idx), around, np.uint8)
                self.assertEqual(answer(ref.sand_points, classes, sample), answer(beaches.sand_points, classes, sample))


if __name__ == "__main__":
    unittest.main()
