"""Reads the app's own pickled working files (a geotile's skin inputs, blockworker._skin_inputs; the parsed airports,
airports.Store._parsed) as plain data: Python's own values, numpy arrays and scalars, and the classes the caller names.
Any other name in a file is refused (pickle.UnpicklingError), and the callers make the file again.

The files are written by pickle.dumps as before. What a new kind of value in them needs: a dtype here (DTYPES), or its
class in the caller's classes. Text arrays (dtype U) and object arrays are not read; a numpy str is. The files are the
same PC's: native byte order, so an array in the other one must not be written."""
import pickle
from collections import Counter

import numpy as np

# The numeric types by the name a pickle has for them. numpy's shared instances: the state a pickle sets on a dtype
# (its byte order, native here) leaves these as they are (descriptor.c arraydescr_setstate).
DTYPES = {s: np.dtype(s) for s in ("b1", "i1", "i2", "i4", "i8", "u1", "u2", "u4", "u8", "f2", "f4", "f8")}


class _Text:
    """Stands for a numpy str's dtype ("U5"): _Scalar needs no more of it."""
    __slots__ = ()

    def __setstate__(self, state):
        pass


_TEXT = _Text()


# (what a pickle calls: instances without attributes, so that a file's state cannot be set on them)
class _DType:
    __slots__ = ()

    def __call__(self, name, align=False, copy=True):
        if type(name) is str and name[:1] == "U" and name[1:].isdigit():
            return _TEXT
        got = DTYPES.get(name)
        if got is None:
            raise pickle.UnpicklingError(f"dtype {name!r}")
        return got


class _NdArray:
    """numpy.ndarray as _Reconstruct's first argument: never called."""
    __slots__ = ()


class _Reconstruct:
    """numpy's _reconstruct as an array's pickle calls it (protocol 4): an empty array, its state set after."""
    __slots__ = ()

    def __call__(self, cls, shape, kind):
        if cls is not _NDARRAY or shape != (0,) or kind != b"b":
            raise pickle.UnpicklingError("not an array's own _reconstruct")
        return np.ndarray((0,), "b")


class _FromBuffer:
    """numpy's _frombuffer (protocol 5)."""
    __slots__ = ()

    def __call__(self, buf, dtype, shape, order, axis_order=None):
        if type(buf) not in (bytes, bytearray) or not isinstance(dtype, np.dtype):
            raise pickle.UnpicklingError("not an array's own _frombuffer")
        a = np.frombuffer(buf, dtype=dtype)
        if order == "K" and axis_order is not None:
            return a.reshape(shape, order="C").transpose(axis_order)
        return a.reshape(shape, order=order)


class _Scalar:
    """numpy's scalar: np.float64, np.int64, np.bool_ ..., np.str_."""
    __slots__ = ()

    def __call__(self, dtype, data):
        if type(data) is bytes and dtype is _TEXT:
            return np.str_(data.decode("utf-32-le").rstrip("\0"))
        if type(data) is not bytes or not isinstance(dtype, np.dtype) or len(data) != dtype.itemsize:
            raise pickle.UnpicklingError("not a scalar's own data")
        return np.frombuffer(data, dtype=dtype)[0]


class _Counter:
    """collections.Counter as its pickle calls it, for a caller's classes (COUNTER)."""
    __slots__ = ()

    def __call__(self, counts):
        if type(counts) is not dict:
            raise pickle.UnpicklingError("not a Counter's own data")
        return Counter(counts)


COUNTER = _Counter()
_NDARRAY = _NdArray()
_NAMES = {("numpy", "dtype"): _DType(), ("numpy", "ndarray"): _NDARRAY}
for _core in ("numpy._core", "numpy.core"):         # (numpy 2's name and numpy 1's)
    _NAMES[f"{_core}.multiarray", "_reconstruct"] = _Reconstruct()
    _NAMES[f"{_core}.multiarray", "scalar"] = _Scalar()
    _NAMES[f"{_core}.numeric", "_frombuffer"] = _FromBuffer()


class _Reader(pickle.Unpickler):
    def __init__(self, f, classes):
        super().__init__(f)
        self._classes = classes

    def find_class(self, module, name):
        got = _NAMES.get((module, name)) or self._classes.get((module, name))
        if got is None:
            raise pickle.UnpicklingError(f"{module}.{name} is not in this file's types")
        return got


def load(f, classes=None):
    """The object pickled in the open file f. classes: {(module, name): class} it may hold besides the plain values
    (COUNTER for collections.Counter). pickle.UnpicklingError for anything else in it and for a damaged file (EOFError
    when it is cut short)."""
    try:
        return _Reader(f, classes or {}).load()
    except (pickle.UnpicklingError, EOFError, OSError, MemoryError):
        raise
    except Exception as e:      # (a damaged file raises nearly anything: ValueError, KeyError, UnicodeDecodeError ...)
        raise pickle.UnpicklingError(f"{type(e).__name__}: {e}") from e
