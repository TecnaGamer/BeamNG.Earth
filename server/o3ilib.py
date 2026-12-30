"""The native library of open3dEarth's instruction files (native/o3i, built by tools/build_o3i.py): its C interface, for
o3i.py (buildings) and o3iground.py (ground). It checks every file against its digest; nothing is written.
"""
import ctypes
import functools
import hashlib
import json
import math
import os
import sys

import numpy as np

import fast

ABI = 3                         # the library's interface (o3i_abi)
OPS = {"info": 1, "near": 2, "list": 3, "mesh": 4, "heights": 5}


class Buf(ctypes.Structure):
    _fields_ = [("ptr", ctypes.POINTER(ctypes.c_uint8)), ("len", ctypes.c_size_t), ("cap", ctypes.c_size_t)]


# (name, result, arguments) of the C interface
C_CALLS = (("o3i_abi", ctypes.c_uint32, ()),
           ("o3i_open", ctypes.c_int32, (ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint64),
                                         ctypes.POINTER(Buf))),
           ("o3i_call", ctypes.c_int32, (ctypes.c_uint64, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t,
                                         ctypes.POINTER(Buf))),
           ("o3i_free", None, (ctypes.POINTER(Buf),)),
           ("o3i_close", None, (ctypes.c_uint64,)))


class Refused(Exception):
    """The files (or a request) are no good: the same answer every time."""


class Unread(Exception):
    """Not to be had now: a file missing or not its digest, a panic."""


@functools.lru_cache(maxsize=4)
def _digest(path, _size, _mtime):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


def _load():
    """The library with the C interface: earthfast when it has it, else native/o3i/o3i_native (a
    checkout's own build: outside server, which tools/package.py packs whole). Refused: none."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (getattr(fast._ef, "__file__", None),
                 os.path.join(os.path.dirname(here), "native", "o3i",
                              "o3i_native" + (".dll" if sys.platform == "win32" else ".so"))):
        if not path or not os.path.isfile(path):
            continue
        try:
            lib = ctypes.CDLL(path)
            for name, result, args in C_CALLS:
                fn = getattr(lib, name)
                fn.restype, fn.argtypes = result, list(args)
            at = os.stat(path)
            lib.digest = _digest(path, at.st_size, at.st_mtime_ns)
        except (OSError, AttributeError):
            continue
        return lib
    raise Refused("its native library is not built (tools/build_o3i.py)")


def _answer(lib, code, buf):
    """The bytes of a call's answer, its buffer given back; Refused / Unread for the codes that are not 0."""
    try:
        got = ctypes.string_at(buf.ptr, buf.len) if buf.ptr and buf.len else b""
    finally:
        lib.o3i_free(ctypes.byref(buf))
    if code == 0:
        return got
    why = got.decode("utf-8", "replace")[:300] or f"code {code}"
    raise (Refused if code in (1, 3) else Unread)(why)


def _parse(blob):
    """(the reply's JSON, {name: array}) of a reply blob; Refused when it is not one."""
    try:
        n = int.from_bytes(blob[4:8], "little")
        if blob[:4] != b"O3IB" or 8 + n > len(blob):
            raise ValueError("not a reply")
        head = json.loads(blob[8:8 + n].decode("utf-8"))
        base = (8 + n + 7) // 8 * 8
        arrays = {}
        for name, (dtype, shape, at) in head.get("arrays", {}).items():
            dt = np.dtype(dtype).newbyteorder("<")
            count = math.prod(int(v) for v in shape)
            arrays[name] = np.frombuffer(blob, dt, count, base + int(at)).reshape(shape) if count \
                else np.zeros(shape, dt)
        return head, arrays
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise Refused(f"a reply of the native library is not readable ({type(e).__name__})") from None


class Opened:
    """What o3i_open opened: a site's buildings, or one area of its ground."""

    def __init__(self, lib, what):
        self._lib = lib
        self.library = str(getattr(lib, "digest", ""))      # (in the keys: another build may answer otherwise)
        if lib.o3i_abi() != ABI:
            raise Refused(f"its native library speaks interface {lib.o3i_abi()}, this server {ABI}: build it again "
                          "(tools/build_o3i.py)")
        req = json.dumps(what).encode()
        handle, buf = ctypes.c_uint64(0), Buf()
        code = lib.o3i_open(req, len(req), ctypes.byref(handle), ctypes.byref(buf))
        _answer(lib, code, buf)
        self._handle = handle.value

    def close(self):
        handle, self._handle = self._handle, None
        if handle is not None:
            self._lib.o3i_close(handle)

    def raw(self, op, req):
        """The reply blob of one operation."""
        body, buf = json.dumps(req, allow_nan=False).encode(), Buf()
        code = self._lib.o3i_call(self._handle, OPS[op], body, len(body), ctypes.byref(buf))
        return _answer(self._lib, code, buf)

    def call(self, op, req):
        """(JSON, arrays) of one operation."""
        return _parse(self.raw(op, req))
