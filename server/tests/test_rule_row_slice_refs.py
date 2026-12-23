"""The row-index kernel must release the integers used to slice its NumPy result."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402
import mapgeom  # noqa: E402


@unittest.skipUnless(sys.implementation.name == "cpython", "checks CPython reference counts")
class RuleRowSliceTest(unittest.TestCase):
    def test_slice_bounds_released_after_indexing(self):
        fast.require(664, "rule_row_index")
        bounds = []

        class Order(np.ndarray):
            def __getitem__(self, key):
                if isinstance(key, slice):
                    if key.start:
                        bounds.append(key.start)
                    bounds.append(key.stop)
                return super().__getitem__(key)

        class Features(np.ndarray):
            def argsort(self, *args, **kwargs):
                return super().argsort(*args, **kwargs).view(Order)

        # Two groups, with start and stop bounds outside the small-int cache.
        n = 10_003
        features = np.tile(np.array([1, 0], dtype=np.int32), n).view(Features)
        rows = fast._ef.rule_row_index(features)
        np.testing.assert_array_equal(np.asarray(rows[0]), np.arange(1, 2 * n, 2))
        np.testing.assert_array_equal(np.asarray(rows[1]), np.arange(0, 2 * n, 2))
        del rows
        self.assertEqual(bounds, [n, n, 2 * n])

        # Construct fresh equal integers. Each list should own one reference
        # per element after NumPy has consumed the short-lived slices.
        control = [int(str(value)) for value in bounds]

        def counts(items):
            return [sys.getrefcount(items[i]) for i in range(len(items))]

        self.assertEqual(counts(bounds), counts(control), "native slice bounds still retained")


class RuleSliceTest(unittest.TestCase):
    def test_many_groups_share_a_writable_stable_order(self):
        feature = np.tile(np.arange(700, dtype=np.int32)[::-1], 2)
        table = mapgeom.RuleTable(feature, None, None, None)
        self.assertEqual(table.rows(560).tolist(), [139, 839])
        self.assertIs(table.rows(0).base, table.rows(560).base)
        self.assertTrue(table.rows(560).flags.writeable)
        table.rows(560)[0] = 17
        self.assertEqual(int(table.rows(560).base[1120]), 17)
        self.assertEqual(table.rows(699).tolist(), [0, 700])
