"""The plan sets a planning region keeps in memory: the short form gives the same pack back, bit for bit."""
import os
import sys
import unittest
from unittest import mock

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
    a, b = (x if isinstance(x, dict) else x.__dict__ for x in (a, b))
    if sorted(a) != sorted(b):
        return False
    for k, v in a.items():
        w = b[k]
        if isinstance(v, dict):
            if type(w) is not dict or not same(v, w):
                return False
        elif isinstance(v, grading._Sparse):
            if type(w) is not type(v) or not same({s: getattr(v, s) for s in v.__slots__ if s != "fill"},
                                                  {s: getattr(w, s) for s in v.__slots__ if s != "fill"}):
                return False
        elif isinstance(v, np.ndarray):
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
            self.assertLess(short.nbytes, 0.5 * pack.nbytes)

    def test_round_trip_of_a_large_town_s_pack(self):
        """PlanPack._keep's packed arrays (a dict of its own, int32 and _Sparse): taken along, counted, the same back."""
        for seed in range(12):
            ps = plans(seed)
            ref = grading.merge_plan_set(ps)
            with mock.patch.object(grading.PlanPack, "WHOLE_MAX", 0):
                pack = grading.merge_plan_set(ps)
            self.assertTrue(pack._small)
            short = plansetmem.Packed(pack)
            got = short.whole()
            self.assertTrue(same(pack, got))
            self.assertEqual(got.nbytes, pack.nbytes)
            self.assertLess(short.nbytes, 0.8 * pack.nbytes)
            held = [*short.rest.values(), *(x for h in short.arrays.values() for x in h[2:])]
            self.assertEqual(short.nbytes, sum(getattr(v, "nbytes", 0) for v in held))
            for k in ("a", "b", "of", "nb", "rk", "cut", "abd", "ba", "bb"):    # (as Rust made them)
                x, y = np.asarray(getattr(got, k)), np.asarray(getattr(ref, k))
                self.assertEqual((x.dtype, x.shape, x.tobytes()), (y.dtype, y.shape, y.tobytes()), k)

    def test_the_arrays_only_some_packs_have(self):
        """width_delta and probe_half (roads drawn at their surface's width, roads widened in places)."""
        from test_plan_sets import plans_of
        for whole_max in (0, 1 << 40):
            with mock.patch.object(grading.PlanPack, "WHOLE_MAX", whole_max):
                pack = grading.merge_plan_set(plans_of(1, 60))
            for least in (1, plansetmem.MIN_BYTES):
                with mock.patch.object(plansetmem, "MIN_BYTES", least):
                    got = plansetmem.Packed(pack).whole()
                self.assertTrue(same(pack, got))
                for k in ("width_delta", "probe_half"):
                    want = np.asarray(getattr(pack, k))
                    self.assertTrue(want.any())
                    self.assertEqual(np.asarray(getattr(got, k)).tobytes(), want.tobytes())

    def test_a_long_run(self):
        """70,000 segments: runs and road ends past an int16's rows, the uint8 flags packed too."""
        n = 70000
        pack = grading.PlanPack.__new__(grading.PlanPack)
        rng = np.random.default_rng(3)
        a, za, ends = rng.random((n, 2)), rng.random(n), [40000, 50000, 65000, n - 1]
        b, zb = np.roll(a, -1, axis=0), np.roll(za, -1)
        b[ends], zb[ends] = rng.random((4, 2)), rng.random(4)
        st = np.repeat(np.array([1, 0, 2], np.uint8), [35000, 34000, 1000])
        pack.__dict__.update(a=a, b=b, za=za, zb=zb, st=st, h=np.full(n, 3.5))
        short = plansetmem.Packed(pack)
        self.assertEqual(set(short.arrays), {"b", "zb", "st", "h"})
        self.assertTrue(same(pack, short.whole()))
        self.assertEqual(short.nbytes, short.own + a.nbytes + za.nbytes)

    def test_what_it_only_remembers_is_left_out(self):
        pack = grading.merge_plan_set(plans(0))
        n = pack.nbytes
        pack._batter_window, pack._ext = ((0, 0, 1, 1), None, 10 ** 6), (1, 2, 3)
        self.assertEqual(pack.nbytes, n + 10 ** 6)
        got = plansetmem.Packed(pack).whole()
        self.assertTrue(same(got, grading.merge_plan_set(plans(0))))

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
        k = np.arange(n)                # (a road's links: into the next and from the one before, a road's end -1)
        for dtype in (np.int32, np.int64):
            nb = np.stack([2 * k - 1, 2 * k + 2], axis=1).astype(dtype)
            nb[[0, 700, 1500], 0] = nb[[699, 1499, n - 1], 1] = -1
            pack.__dict__.update(nb=nb, _small={"nb": nb.copy(), "of": np.repeat(k[:20], 100).astype(dtype)})
            short = plansetmem.Packed(pack)
            self.assertTrue(same(pack, short.whole()))
            self.assertEqual({"nb", ("_small", "nb"), ("_small", "of")} - set(short.arrays), set())


class WhileRead(unittest.TestCase):
    def test_a_value_kept_on_the_pack_while_it_is_shortened(self):
        from types import SimpleNamespace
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
