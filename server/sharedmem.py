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
import platform
import sys

import numpy as np

# (x86 alone: a store is seen by the other CPUs in program order there, so the mark never shows before the bytes)
ON = (sys.platform == "win32" and os.environ.get("BNGE_SHAREDMEM", "1") != "0"
      and platform.machine().lower() in ("amd64", "x86_64"))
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
