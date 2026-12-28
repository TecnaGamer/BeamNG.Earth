"""The plan sets a planning region keeps in memory: the short form gives the same pack back, bit for bit."""
import os
import sys
import threading
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import grading  # noqa: E402
import plansetmem  # noqa: E402


def plans(seed, n=60):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        m = int(rng.integers(2, 40))
        xy = np.cumsum(rng.uniform(1, 9, (m, 2)), axis=0) + rng.uniform(-900, 900, 2)
        cut = np.full((m - 1, 6), np.nan)
        if i % 5 == 0:
            cut[m // 3:m // 2] = rng.uniform(0, 3, 6)
        p = grading.Plan(xy, rng.uniform(0, 30, m), float(rng.uniform(2, 8)), (i % 7 == 0, False),
                         cut if i % 2 else None, None)
        p.rid = int(rng.integers(0, 1 << 40))
        out.append(p)
    return out


def same(a, b):
    if list(a.__dict__) != list(b.__dict__) and sorted(a.__dict__) != sorted(b.__dict__):
        return False
    for k, v in a.__dict__.items():
        w = b.__dict__[k]
        if isinstance(v, np.ndarray):
            if v.dtype != w.dtype or v.shape != w.shape or v.tobytes() != w.tobytes() or not w.flags.c_contiguous:
                return False
        elif v != w:
            return False
    return True


class PlanSetMemTest(unittest.TestCase):
    def test_round_trip(self):
        for seed in range(12):
            pack = grading.merge_plan_set(plans(seed))
            short = plansetmem.Packed(pack)
            self.assertTrue(same(pack, short.whole()))
            self.assertLess(short.nbytes, 0.5 * plansetmem.nbytes(pack))

    def test_odd_values(self):
        pack = grading.PlanPack.__new__(grading.PlanPack)
        n = 2000
        cut = np.zeros((n, 6))
        cut[500:900] = -0.0
        cut[900:1200] = np.nan
        cut.view(np.uint64)[1000, 2] = 0x7FF8000000000001       # (another NaN)
        rng = np.random.default_rng(1)
        pack.__dict__.update(cut=cut, a=rng.random((n, 2)), b=rng.random((n, 2)), za=np.zeros(n), zb=np.zeros(n),
                             nb=rng.integers(-1, 9, (n, 2)), st=np.zeros(n, np.uint8), few=np.arange(3), none=None, n=n)
        self.assertTrue(same(pack, plansetmem.Packed(pack).whole()))

    def test_memo(self):
        lock, memo, packs = threading.Lock(), {}, []
        for k in range(8):
            packs.append(grading.merge_plan_set(plans(k)))
            memo[k] = ([], packs[-1])
        old, plansetmem.HOT_MB = plansetmem.HOT_MB, 2.5 * plansetmem.nbytes(packs[0]) / 1e6
        try:
            plansetmem.shorten(memo, lock)
            self.assertIs(memo[7][1], packs[7])
            self.assertIs(type(memo[0][1]), plansetmem.Packed)
            got = plansetmem.read(memo, 0, lock)
            self.assertTrue(same(got[1], packs[0]))
            self.assertIs(memo[0], got)
            self.assertEqual(list(memo)[-1], 0)
            self.assertIsNone(plansetmem.read(memo, 99, lock))
        finally:
            plansetmem.HOT_MB = old


class WhileRead(unittest.TestCase):
    def test_a_value_kept_on_the_pack_while_it_is_shortened(self):
        from types import SimpleNamespace
        from unittest import mock
        pack = SimpleNamespace(h=np.zeros(4096), rh=np.ones(4096))
        real = plansetmem._bits

        def bits(a):
            pack._batter_window = "kept by another thread"      # (a dict that grows while it is gone through: RuntimeError)
            return real(a)
        with mock.patch.object(plansetmem, "_bits", bits):
            got = plansetmem.Packed(pack).whole()
        np.testing.assert_array_equal(got.h, pack.h)
        np.testing.assert_array_equal(got.rh, pack.rh)


if __name__ == "__main__":
    unittest.main()
