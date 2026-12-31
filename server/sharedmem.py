"""Read-only arrays the server's processes hold once between them (Windows): a block of memory with a name (a section
backed by the page file), filled by the first process that needs it and mapped by the others.

Every worker unpacked and kept its own copy of the same elevation tiles: 97 MB of a road worker's 660 MB after a 3 km
drive, the same again in the next one (2026-12-22). A block is freed
by the system when the last process lets go of its last array (a crash included): no file, nothing written to disk, nothing to
clean up. Elsewhere than Windows blocks() is False and every caller keeps its own copy, as before; BNGE_SHAREDMEM=0: the
same on Windows.

    a = sharedmem.take(name, nbytes, make)      # uint8 (nbytes,), read only; make() -> the bytes, called when not there

name says exactly what the bytes are (the file they come from, its time and size): two processes asking for one name
fill it with the same bytes, so two filling it at once do no harm; the mark after the bytes is set once they are all in.
"""
import hashlib
import os
import sys

import numpy as np

_AMD64 = 0x8664             # IMAGE_FILE_MACHINE_AMD64


def _native_machine():
    """The machine Windows itself runs on (IMAGE_FILE_MACHINE_*), whatever this process is built for, or None."""
    try:
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL("kernel32")       # (its own object: the argtypes below are nobody else's)
        k.GetCurrentProcess.restype = w.HANDLE
        k.IsWow64Process2.argtypes = [w.HANDLE, ctypes.POINTER(w.USHORT), ctypes.POINTER(w.USHORT)]
        k.IsWow64Process2.restype = w.BOOL
        mine, native = w.USHORT(), w.USHORT()
        ok = k.IsWow64Process2(k.GetCurrentProcess(), ctypes.byref(mine), ctypes.byref(native))
        return native.value if ok else None
    except (ImportError, OSError, AttributeError):      # (AttributeError: a Windows 10 before 1709 has no such call)
        return None


def _on():
    """Windows on an x86-64 CPU, and not switched off. x86 alone: a store is seen by the other CPUs in program order
    there, so the mark never shows before the bytes. An x64 Python emulated on an ARM machine has PROCESSOR_ARCHITECTURE
    AMD64 too, and what PROCESSOR_IDENTIFIER says there was not checked on such a machine: the system is asked, and
    without its clear answer it is off. (Not platform.machine(): that asks WMI from Python 3.12 on, in every worker's
    start.)"""
    return (sys.platform == "win32" and os.environ.get("BNGE_SHAREDMEM", "1") != "0"
            and os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() == "AMD64"
            and "ARM" not in os.environ.get("PROCESSOR_IDENTIFIER", "").upper()
            and _native_machine() == _AMD64)


ON = _on()
MIN_BYTES = 16384           # smaller ones are not worth two handles and a 64 KB piece of address space
_MARK = b"BNGEFULL"
_PAD = 64
stats = {"made": 0, "found": 0, "failed": 0}


def blocks():
    return ON


def file_name(path, fh):
    """A name's part for the open file fh, read at path: its path, size and time. From the handle the bytes are read
    from, not from a look at the path: a file replaced in between gave one version's bytes the other's name."""
    st = os.fstat(fh.fileno())
    return f"{os.path.normcase(os.path.abspath(path))}|{st.st_size}|{st.st_mtime_ns}"


def _open(name, nbytes):
    """(the mapping, where the mark is) of the block, made when no process has it; or None."""
    import mmap
    at = -(-nbytes // _PAD) * _PAD
    tag = "Local\\bnge-" + hashlib.sha1(f"{name}|{nbytes}".encode("utf-8", "surrogatepass")).hexdigest()
    try:
        return mmap.mmap(-1, at + _PAD, tagname=tag), at
    except (OSError, ValueError):       # (out of memory, a name in use for something else)
        stats["failed"] += 1
        return None


def take(name, nbytes, make):
    """The block's bytes as a read-only uint8 array (nbytes,), or None (off, too small, not to be had: the caller keeps
    its own copy). make() gives a buffer of nbytes when no process has filled the block; what it raises is raised here,
    and None from it, or another size, is None."""
    if not ON or nbytes < MIN_BYTES:
        return None
    got = _open(name, nbytes)
    if got is None:
        return None
    mm, at = got
    if mm[at:at + len(_MARK)] != _MARK:
        raw = make()
        if raw is None:
            return None
        raw = memoryview(raw).cast("B")
        if len(raw) != nbytes:
            return None
        mm[:nbytes] = raw
        mm[at:at + len(_MARK)] = _MARK
        stats["made"] += 1
    else:
        stats["found"] += 1
    a = np.frombuffer(mm, np.uint8, nbytes)
    a.flags.writeable = False
    return a
