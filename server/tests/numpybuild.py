"""The numpy build the native kernels' two-NaN rule was fitted to, and the byte comparison that follows from it.

Which of two different NaNs (np.nan, and inf * 0's default NaN) numpy keeps when they meet is its compiled loops' choice,
and numpy's wheels for other versions and Pythons are compiled apart and choose differently (the mini PC's 3.12 wheel,
gate batch212; numpy 2.3.1 for CPython 3.13 here). The kernels' rule is the fitted build's: on any other build a result
with a NaN is the same as numpy's by its NaNs' places (a NaN is a NaN) and by the bytes of everything else."""
import os
import sys

import numpy as np

FITTED_BUILD = (np.__version__ == "2.5.4" and sys.version_info[:2] == (3, 14)
                and os.uname().machine in ("x86_64", "AMD64") if hasattr(os, "uname") else False)


def _without_payloads(a):
    """a's bytes with every NaN (a complex number's parts apart) made the one default NaN."""
    a = np.ascontiguousarray(a)
    if a.dtype.kind == "c":
        a = a.view(np.dtype(f"f{a.dtype.itemsize // 2}"))
    if a.dtype.kind == "f":
        a = np.where(np.isnan(a), np.array(np.nan, a.dtype), a)
    return a.tobytes()


def same(got, want):
    """The same type, dtype, shape and bytes; off the fitted build, NaNs' payloads and signs aside."""
    if type(got) is not type(want):
        return False
    g, w = np.asarray(got), np.asarray(want)
    if g.dtype != w.dtype or g.shape != w.shape:
        return False
    if FITTED_BUILD:
        return g.tobytes() == w.tobytes()
    return _without_payloads(g) == _without_payloads(w)
