"""Runway profile smoothing memory (GitHub issues 1540 / 1541: MemoryError, a (299, 299, 299) float64 array in
runwaygeom._smooth -> dnp.matmul on 1.10.1-beta).

The cause: dnp.matmul's numpy arithmetic before earthfast 472 summed k > 8 products as
np.add.reduce(a[..., :, :, None] * b[..., None, :, :], axis=-2), which first makes the (n, k, m) array of every
product. _smooth's di.T @ di is (k, k) @ (k, k), k = n - 2 profile stations (n up to 301 for a runway up to 4.5 km,
n = L / 15 m + 1 beyond), so it made a k^3 array: 204 MiB at k = 299, 4 GB for a 12 km runway. The Rust kernel
(earthfast 472, dmmatmul.rs) writes the sums straight into the (k, k) result, byte for byte the same values, so the
smoother's memory is now quadratic (a few dense (k, k) matrices).

These tests keep it that way and pin the bytes:
- the gauge: the old matmul (test_dnp_matmul_native.ref_matmul, verbatim) in _smooth is seen allocating k^3 floats
  (a small k, so the test stays cheap), so the cap below would catch a return of the cubic array;
- the cap: _smooth at the longest runway in the OurAirports data (5.3 km: n = 353) and a 12 km one stays under a
  quadratic budget (tracemalloc sees numpy's allocations; the Rust kernels' own operand copies are O(k^2) too and are
  not traced);
- the bytes: _smooth with the old matmul and with the kernel give identical bytes on random profiles, across k <= 8
  (the column loop), k > 8 and numpy's 128-element pairwise blocks.
"""
import math
import sys
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dnp  # noqa: E402
import runwaygeom as rg  # noqa: E402
from test_dnp_matmul_native import ref_matmul  # noqa: E402


def stations(length_m):
    """n and ds of runwaygeom.plan's profile for a runway of length_m."""
    ds = min(15.0, max(3.0, length_m / 300.0))
    n = int(math.ceil(length_m / ds)) + 1
    return n, length_m / (n - 1)


def peak_bytes(fn):
    """fn()'s peak traced allocation (bytes)."""
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def budget(k):
    """A quadratic memory budget for _smooth over k interior stations: 16 dense (k + 2)^2 float64 matrices (it holds
    about 5) plus 1 MiB; far below the old k^3 products array for every k in the tests."""
    return 16 * (k + 2) ** 2 * 8 + (1 << 20)


class MemoryTest(unittest.TestCase):
    def test_gauge_sees_the_old_cubic_array(self):
        """The old matmul in _smooth allocates the k^3 products (so the cap test would fail on it)."""
        n = 101
        k = n - 2
        r = np.random.default_rng(1540).standard_normal(n)
        with mock.patch.object(dnp, "matmul", ref_matmul):
            peak = peak_bytes(lambda: rg._smooth(r, 7.0, 1e6))
        self.assertGreaterEqual(peak, k ** 3 * 8)
        self.assertGreater(peak, budget(k))

    def test_smooth_memory_is_quadratic(self):
        """_smooth at the issue's k = 299, the longest runway in the data (5279 m) and a 12 km one: under the
        quadratic budget, below the old k^3 array by far."""
        for length in (4485.0, 5279.0, 12000.0):
            n, ds = stations(length)
            k = n - 2
            r = np.random.default_rng(int(length)).standard_normal(n)
            peak = peak_bytes(lambda: rg._smooth(r, ds, 1e6))
            with self.subTest(length=length, k=k):
                self.assertLess(peak, budget(k))
                self.assertLess(peak, k ** 3 * 8 // 8)

    def test_plan_memory(self):
        """A whole plan of a 5.3 km runway over a gently rolling DEM stays far below the old 346 MiB products."""
        from test_runwaygeom import make
        rw = make(length=5279.0, width=60.0)

        def elev(lat, lon):
            lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
            return 100.0 + 3.0 * np.sin((lon - rg.geometry(rw).lon_c) * 900.0) + 2.0 * np.cos(lat * 700.0)
        n, _ = stations(5279.0)
        peak = peak_bytes(lambda: rg.plan(rw, elev))
        self.assertLess(peak, 64 << 20)
        self.assertLess(peak, (n - 2) ** 3 * 8 // 4)


class BytesTest(unittest.TestCase):
    def test_kernel_matches_old_matmul_bytes(self):
        """_smooth with the kernel and with the old matmul: identical bytes (random profiles, spacings, lambdas)."""
        rng = np.random.default_rng(1541)
        ns = list(range(3, 14)) + [40, 129, 130, 131, 132] + [int(x) for x in rng.integers(14, 140, 6)]
        for n in ns:
            for _ in range(2):
                r = rng.standard_normal(n) * float(rng.choice([0.01, 1.0, 30.0]))
                ds = float(rng.uniform(3.0, 15.0))
                lam = float(rg.LAMBDAS[int(rng.integers(0, len(rg.LAMBDAS)))])
                got = rg._smooth(r, ds, lam)
                with mock.patch.object(dnp, "matmul", ref_matmul):
                    want = rg._smooth(r, ds, lam)
                with self.subTest(n=n, ds=ds, lam=lam):
                    self.assertEqual(got.dtype, want.dtype)
                    self.assertEqual(got.tobytes(), want.tobytes())

    def test_plan_makes_its_matrix_once(self):
        """The smoother's matrix is made once a runway, not once a lambda tried, and the plan's bytes are those with
        a matrix made for every trial: a paved runway, and an unpaved strip fitted twice (relaxed)."""
        from test_runwaygeom import make

        def elev(lat, lon):
            lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
            return 100.0 + 9.0 * np.sin(lon * 1500.0) + 2.0 * np.cos(lat * 700.0)
        smooth, matmul = rg._smooth, dnp.matmul
        for paved in (True, False):
            rw = make(length=1800.0, width=30.0, paved=paved)
            with mock.patch.object(dnp, "matmul", side_effect=matmul) as made, \
                    mock.patch.object(rg, "_smooth", side_effect=smooth) as tried:
                got = rg.plan(rw, elev)
            with mock.patch.object(rg, "_smooth", side_effect=lambda r, ds, lam, _b=None: smooth(r, ds, lam)):
                want = rg.plan(rw, elev)
            with self.subTest(paved=paved):
                self.assertGreater(tried.call_count, 3)
                self.assertEqual(made.call_count, 1)
                self.assertEqual(got.stats["relaxed"], not paved)
                self.assertEqual(got.z.tobytes(), want.z.tobytes())
                self.assertEqual((got.lam, got.blend, got.end_grades, got.stats),
                                 (want.lam, want.blend, want.end_grades, want.stats))

    def test_normal_matrix_bytes(self):
        """The (k, k) normal matrix itself, di.T @ di as _smooth builds it: identical bytes."""
        for n in (5, 12, 100, 131):
            d2 = np.zeros((n - 2, n))
            i = np.arange(n - 2)
            d2[i, i], d2[i, i + 1], d2[i, i + 2] = 1.0, -2.0, 1.0
            d2 /= 7.3 * 7.3
            di = d2[:, 1:-1]
            with self.subTest(n=n):
                self.assertEqual(dnp.matmul(di.T, di).tobytes(), ref_matmul(di.T, di).tobytes())


if __name__ == "__main__":
    unittest.main()
