"""For the tests of a Rust port against the Python it replaced (<group>_reference.py): answers as bits, and which
functions of the native module a call reached. No tolerance: a difference is a finding."""
import struct

import numpy as np

import fast


def bits(v):
    """v as something whose == is bit equality: the types, the dtypes, -0.0 and NaN count."""
    if isinstance(v, np.ndarray):
        return ("array", v.dtype.str, v.shape, v.tobytes())
    if isinstance(v, dict):
        return ("dict", [(bits(k), bits(x)) for k, x in v.items()])
    if isinstance(v, (list, tuple)):
        return (type(v).__name__, [bits(x) for x in v])
    if isinstance(v, float):
        return ("float", struct.pack("<d", v))
    return (type(v).__name__, v)


def answer(fn, *args, **kw):
    """fn's answer as bits, or the kind of error it raised."""
    try:
        return bits(fn(*args, **kw))
    except (ValueError, TypeError, IndexError, KeyError, OverflowError, ZeroDivisionError) as e:
        return ("raised", type(e).__name__)


class Reached:
    """with Reached(module, "_kernel") as names: the native module's functions asked for meanwhile are in names
    (_kernel: the module's cached function that hands the native module out, asked anew)."""

    def __init__(self, module, *cached):
        self.cached = [getattr(module, name) for name in cached]
        self.names = set()

    def __enter__(self):
        native, names = fast._ef, self.names

        class Native:
            def __getattr__(self, name):
                names.add(name)
                return getattr(native, name)
        self.native = native
        for f in self.cached:
            f.cache_clear()
        fast._ef = Native()
        return names

    def __exit__(self, *exc):
        fast._ef = self.native
        for f in self.cached:
            f.cache_clear()
