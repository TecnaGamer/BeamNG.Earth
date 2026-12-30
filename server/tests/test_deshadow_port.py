"""The terrain shadow fit's Rust port (PR #2422) against the code it replaced, bit for bit: horizon_tan, score_grid and
fit_sun of server/deshadow.py, and how often each gives its worker's time back (pacer.pace).

GOLDEN holds the answers of the old code: server/deshadow.py at 352942b06 with the native module committed there (738:
earthfast.shadow_horizon and earthfast.sun_scores, which called pacer.pace from Rust). To make it again, unpack that
commit's server/*.py and server/earthfast.abi3.so into an empty folder, copy this file into its server/tests/, and run
there:  python3 server/tests/test_deshadow_port.py --golden
The inputs are integers over powers of two (no random generator, no libm), so they are the same on every machine; a
NaN's sign and payload are the CPU's choice, so every NaN is hashed as the same one."""
import hashlib
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deshadow as ds  # noqa: E402

BATCH = 16                                          # steps between two pacing points
HORIZON_AZ = (0.0, 37.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 333.5)
SCORE_AZ = (0.0, 37.0, 90.0, 142.5, 180.0, 225.0, 270.0, 333.5)
SCORE_EL = (25.0, 40.0, 55.5, 80.0)


def noise(n, salt):
    """(n, n) integers 0 .. 255 without a pattern: an integer hash of the cell."""
    y, x = np.mgrid[0:n, 0:n].astype(np.uint64)
    v = (x * np.uint64(374761393) + y * np.uint64(668265263) + np.uint64(salt * 1274126177)) & np.uint64(0xffffffff)
    v = ((v ^ (v >> np.uint64(13))) * np.uint64(1103515245)) & np.uint64(0xffffffff)
    return ((v ^ (v >> np.uint64(16))) & np.uint64(255)).astype(np.int64)


def ridge(n, pad):
    """Heights (eighths of a metre) of a rough ridge running north-north-east, its west side the steeper."""
    m = n + 2 * pad
    y, x = np.mgrid[0:m, 0:m]
    across = 3 * (x - m // 2) + (y - m // 2)
    fall = np.where(across < 0, -40 * across, 6 * across)
    return (np.maximum(1600 - fall, 0) + noise(m, 1) // 4).astype(np.float32) / np.float32(8)


def photo(n):
    """Luminance (256ths): a dark band west of the crest, as under a sun half way up in the east, with a texture."""
    y, x = np.mgrid[0:n, 0:n]
    across = 3 * (x - n // 2) + (y - n // 2)
    return (np.where((across < 0) & (across > -79), 40, 150) + noise(n, 2) // 8).astype(np.float32) / np.float32(256)


def with_nan(h, y, x):
    h = h.copy()
    h[y, x] = np.nan
    return h


# name: (padded heights, luminance, cell size, pad). pad 37 and 38 are no multiples of 4: the fit drops their first rows
CASES = {
    "ridge": (ridge(64, 37), photo(64), 8.0, 37),
    "ridge, pad 38": (ridge(64, 38), photo(64), 8.0, 38),
    "constant luminance": (ridge(64, 37), np.full((64, 64), 0.375, np.float32), 8.0, 37),
    "NaN in the pad": (with_nan(ridge(64, 37), 36, 83), photo(64), 8.0, 37),
    "NaN in the window": (with_nan(ridge(64, 37), 70, 71), photo(64), 8.0, 37),
    "stop below one cell": (ridge(64, 37) / np.float32(256), photo(64), 8.0, 37),
    "window 2 x 2": (ridge(2, 37), photo(2), 8.0, 37),
    "window 8 x 8": (ridge(8, 37), photo(8), 8.0, 37),      # (the fit's coarse grid is 2 x 2)
    "flat": (np.full((138, 138), 12.5, np.float32), photo(64), 8.0, 37),
}
NO_FIT = ("window 2 x 2",)                          # nothing is left of it on the fit's grids


def digest(*arrays):
    h = hashlib.sha256()
    for a in arrays:
        a = np.array(a)
        a = a.astype(a.dtype.newbyteorder("<"))
        a[np.isnan(a)] = np.nan
        h.update(f"{a.dtype.str}{a.shape}".encode())
        h.update(a.tobytes())
    return h.hexdigest()[:32]


def paced(f):
    """(f(), the calls of pacer.pace during it)"""
    with mock.patch.object(ds.pacer, "pace") as pace:
        out = f()
    return out, pace.call_count


def horizons(case, **kw):
    hpad, L, res, pad = CASES[case]
    return paced(lambda: [ds.horizon_tan(hpad, res, pad, len(L), az, **kw) for az in HORIZON_AZ])


def scores(case):
    hpad, L, res, pad = CASES[case]
    return paced(lambda: ds.score_grid(hpad, L, res, pad, SCORE_AZ, SCORE_EL))


def fit(case):
    out, calls = paced(lambda: ds.fit_sun(*CASES[case]))
    return [np.array([out[k] for k in ("az", "el", "r2", "mcc")], np.float64)], calls


def answers():
    out = {}
    for case, (_h, _L, res, _pad) in CASES.items():
        runs = {"horizon": horizons(case), "horizon, short": horizons(case, max_dist=res * 0.75), "score": scores(case)}
        if case not in NO_FIT:
            runs["fit"] = fit(case)
        for what, (arrays, calls) in runs.items():
            out[case, what] = digest(*arrays), calls
    return out


# (case, function): (digest, calls of pacer.pace)
GOLDEN = {
    ("ridge", "horizon"): ("cdcbd0bc9e14f953ce561ec8aaa132e5", 27),
    ("ridge", "horizon, short"): ("fef66c381a55148b04aef5b60a8e3faa", 0),
    ("ridge", "score"): ("8986e42494ff63d071476d5b5e7931f5", 56),
    ("ridge", "fit"): ("b37ad2af4d65eef117d7bee8eccd4df8", 1862),
    ("ridge, pad 38", "horizon"): ("a1e347b513eb5791074de594f8f8a72f", 27),
    ("ridge, pad 38", "horizon, short"): ("fef66c381a55148b04aef5b60a8e3faa", 0),
    ("ridge, pad 38", "score"): ("c9f4bf3122de8ac1958ce845e95ec4be", 56),
    ("ridge, pad 38", "fit"): ("bb5ee2b429e75b52658cdc05776927c6", 1862),
    ("constant luminance", "horizon"): ("cdcbd0bc9e14f953ce561ec8aaa132e5", 27),
    ("constant luminance", "horizon, short"): ("fef66c381a55148b04aef5b60a8e3faa", 0),
    ("constant luminance", "score"): ("cbbd6ae59bef5cbcbb6f674b80769baf", 56),
    ("constant luminance", "fit"): ("a2d48c8e61f971ff0f4f00da9d5e0987", 1807),
    ("NaN in the pad", "horizon"): ("191f16a4144a79cc29bd6ac6b98961af", 27),
    ("NaN in the pad", "horizon, short"): ("fef66c381a55148b04aef5b60a8e3faa", 0),
    ("NaN in the pad", "score"): ("0ddd936ae999bf7d05c7b332b6bd6c6f", 56),
    ("NaN in the pad", "fit"): ("b37ad2af4d65eef117d7bee8eccd4df8", 1862),
    ("NaN in the window", "horizon"): ("a035e957675d4ac271890c9709c34ab0", 27),
    ("NaN in the window", "horizon, short"): ("fef66c381a55148b04aef5b60a8e3faa", 0),
    ("NaN in the window", "score"): ("a9aa061bce5ce8544cec4fe9dfe37dd0", 56),
    ("NaN in the window", "fit"): ("cb3f89e16affe4776b3f46a5923156a9", 1862),
    ("stop below one cell", "horizon"): ("a107eba52623399871d71cc078d53934", 27),
    ("stop below one cell", "horizon, short"): ("fef66c381a55148b04aef5b60a8e3faa", 0),
    ("stop below one cell", "score"): ("9e215cdedaedf733e37f6ad8d0669297", 32),
    ("stop below one cell", "fit"): ("ea22edfa74ee66595729c032f8119960", 1724),
    ("window 2 x 2", "horizon"): ("0c4786ffa7432d0e1c901773e9452f04", 27),
    ("window 2 x 2", "horizon, short"): ("71643134fd54c84cb44bd1ac9b1f6dc8", 0),
    ("window 2 x 2", "score"): ("5c0d9f945b615f863593769af821f0e7", 40),
    ("window 8 x 8", "horizon"): ("29b25e8b9dadea140dbd441adb567149", 27),
    ("window 8 x 8", "horizon, short"): ("ce011697ede2284f3cb9ae34f7236527", 0),
    ("window 8 x 8", "score"): ("813de46c13b1f756fb7df859ee584598", 48),
    ("window 8 x 8", "fit"): ("3323c973f60ffa9ff6a56dce2da4e20c", 1807),
    ("flat", "horizon"): ("831472df0f7a4d54c6341e5a47079700", 27),
    ("flat", "horizon, short"): ("fef66c381a55148b04aef5b60a8e3faa", 0),
    ("flat", "score"): ("cbbd6ae59bef5cbcbb6f674b80769baf", 32),
    ("flat", "fit"): ("a2d48c8e61f971ff0f4f00da9d5e0987", 1724),
}


def batches(res, pad, stop):
    """The pacing points of one azimuth's march: one per BATCH steps begun."""
    d, steps, stop = res, 0, min(stop, (pad - 1.5) * res)
    while d <= stop:
        steps += 1
        d = max(d + res, d * 1.04)
    return math.ceil(steps / BATCH)


def score_calls(hpad, L, res, pad, azs, els):
    n = len(L)
    rise = float(hpad.max()) - float(hpad[pad:pad + n, pad:pad + n].min())
    reach = min(ds.PAD_M, rise / ds.dmath.tan(math.radians(min(els))) + 1.0)
    return len(azs) * (batches(res, pad, reach) + len(els))


class DeshadowPortTest(unittest.TestCase):
    maxDiff = None

    def test_the_old_results_bit_for_bit(self):
        got = answers()
        self.assertEqual(sorted(got), sorted(GOLDEN))
        for key, want in GOLDEN.items():
            with self.subTest(key=key):
                self.assertEqual(got[key], want)

    def test_a_march_paces_once_per_batch(self):
        for case, (_h, _L, res, pad) in CASES.items():
            with self.subTest(case=case):
                self.assertEqual(horizons(case)[1], len(HORIZON_AZ) * batches(res, pad, ds.PAD_M))
                self.assertEqual(horizons(case, max_dist=res * 0.75)[1], 0)
        self.assertEqual(batches(8.0, 37, ds.PAD_M), 3)         # (a full march here is more than one batch)

    def test_scores_pace_once_per_elevation(self):
        for case, args in CASES.items():
            with self.subTest(case=case):
                self.assertEqual(scores(case)[1], score_calls(*args, SCORE_AZ, SCORE_EL))
        for case in ("stop below one cell", "flat"):            # (no step at all: the elevations' calls alone)
            self.assertEqual(scores(case)[1], len(SCORE_AZ) * len(SCORE_EL))

    def test_the_fit_paces_once_per_grid_and_its_scores(self):
        for case in CASES:
            if case in NO_FIT:
                continue
            with self.subTest(case=case), mock.patch.object(ds, "score_grid", side_effect=ds.score_grid) as grid:
                _best, calls = fit(case)
                self.assertEqual(len(grid.call_args_list), 2)
                self.assertEqual(calls, sum(1 + score_calls(*c.args) for c in grid.call_args_list))


if __name__ == "__main__":
    if "--golden" in sys.argv:
        for (case, what), (sha, calls) in answers().items():
            print(f'    ("{case}", "{what}"): ("{sha}", {calls}),')
    else:
        unittest.main()
