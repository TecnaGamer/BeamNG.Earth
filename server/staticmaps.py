"""The species rules' prebuilt maps (ecoregions, leaf type, tree genus; SOURCES.md) shared by the server and its worker
processes: each is decoded once into a .npy in the server's own cache folder (<cache>/staticmaps, keyed by its file's
SHA-256: a new map is a new file) and opened memory-mapped read-only, so every process maps the same pages and only
the parts read are resident (the review of PR #1545: ~175 MB a process when each decoded its own copy).

The folder is private to the server's user (the owner's review, 2026-12-01: a predictable folder in the shared temp
folder, an existing .npy mapped whoever wrote it, the temporary file opened through a planted link): it and every
.npy are checked to be the server user's own and not group- or world-writable (POSIX; on Windows the user's cache
folder is private by its ACL), never followed through a link, and the decoded array is written to a temporary file
created exclusively (O_EXCL) and renamed into place. A process with no cache folder (CACHE_DIR None: tools, tests), a
folder or file that fails the checks, or one that cannot be written or read gives the plain decoded array as before.

    staticmaps.CACHE_DIR = cache_dir        # the server and each worker process, at start (as revisit.CACHE_DIR)
    a = staticmaps.mapped(path, decode)     # decode(): the array of the file at path (read only once)
"""
import hashlib
import os
import secrets
import stat

import numpy as np

CACHE_DIR = None        # the server's cache folder (earthd.Server, blockworker._State); None: no shared copies
SUB = "staticmaps"

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_POSIX = hasattr(os, "getuid")


class Unsafe(OSError):
    """A folder or file in the way that is not the server user's own (or is a link, or writable by others)."""


def folder():
    """Where the decoded maps are kept: <CACHE_DIR>/staticmaps, or None (no cache folder: decode every time)."""
    return os.path.join(CACHE_DIR, SUB) if CACHE_DIR else None


def _check(st, kind):
    """st (an lstat or fstat) must be a kind ("dir" or "file") of the server user's own, not group/world-writable."""
    ok = stat.S_ISDIR(st.st_mode) if kind == "dir" else stat.S_ISREG(st.st_mode)
    if not ok:
        raise Unsafe(f"staticmaps: not a {kind}")
    if _POSIX and (st.st_uid != os.getuid() or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        raise Unsafe(f"staticmaps: a {kind} not the server user's own or writable by others")


def _private_dir(d):
    """d made (0700) if missing, then checked: a real folder (no link), the user's own, no one else may write."""
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    _check(os.lstat(d), "dir")


def _open_checked(p):
    """The .npy at p opened read-only without following a link, checked on the open file itself (no swap between
    the check and the use); None when it is not there."""
    try:
        fd = os.open(p, os.O_RDONLY | _NOFOLLOW | _BINARY)
    except FileNotFoundError:
        return None
    try:
        if not _NOFOLLOW and os.path.islink(p):          # (Windows: no O_NOFOLLOW)
            raise Unsafe("staticmaps: a link")
        _check(os.fstat(fd), "file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _map(f):
    """The array in the open .npy f, memory-mapped read-only from that same file (np.load's mmap_mode takes only a
    path); no object arrays (nothing is unpickled)."""
    with f:
        version = np.lib.format.read_magic(f)
        if version == (1, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(f)
        elif version == (2, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_2_0(f)
        else:
            raise ValueError(f"staticmaps: .npy version {version}")
        if dtype.hasobject:
            raise ValueError("staticmaps: an object array")
        m = np.memmap(f, dtype=dtype, mode="r", shape=shape, order="F" if fortran else "C", offset=f.tell())
    return np.asarray(m)                 # (a plain view of the mapping; the mapping outlives the file object)


def _write(p, a):
    """a saved to p: a new temporary file beside it (O_EXCL, 0600, a random name: never an existing file or link),
    then renamed into place."""
    tmp = f"{p}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            np.save(f, a, allow_pickle=False)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _drop_older(d, base, keep):
    """The earlier versions of base's .npy (a replaced map) removed; one still mapped somewhere (Windows) stays."""
    for n in os.listdir(d):
        q = os.path.join(d, n)
        if n.startswith(base + "-") and n.endswith(".npy") and q != keep:
            try:
                os.remove(q)
            except OSError:
                pass


def mapped(path, decode):
    """decode()'s array for the file at path, memory-mapped from its .npy in folder() (written first by whichever
    process comes first); decode() itself when that cannot be done safely."""
    d = folder()
    if d is None:
        return decode()
    try:
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()[:16]
        _private_dir(d)
        p = os.path.join(d, f"{os.path.basename(path)}-{digest}.npy")
        f = _open_checked(p)
        if f is None:
            a = np.ascontiguousarray(decode())
            try:
                _write(p, a)
                _drop_older(d, os.path.basename(path), p)
            except OSError:              # (another process put it there first, and may have it mapped: Windows)
                pass
            f = _open_checked(p)
            if f is None:
                return a
        return _map(f)
    except (OSError, ValueError):
        return decode()


def decode_png(path, size, mode, dtype):
    """The PNG at path as an array of dtype, its header checked first (Codex r1 P3 on #1545): the format PNG, the size
    (width, height) and the mode those of the map the caller reads, else a ValueError before a pixel is decoded (a
    wrong or swapped file never reaches the rules, nor a decode of a size nobody expects). A missing file raises
    FileNotFoundError."""
    from PIL import Image
    with Image.open(path) as im:
        if im.format != "PNG":
            raise ValueError(f"staticmaps: {os.path.basename(path)} is {im.format}, not a PNG")
        if tuple(im.size) != tuple(size):
            raise ValueError(f"staticmaps: {os.path.basename(path)} is {im.size[0]} x {im.size[1]}, "
                             f"not {size[0]} x {size[1]}")
        if im.mode != mode:
            raise ValueError(f"staticmaps: {os.path.basename(path)} is mode {im.mode}, not {mode}")
        return np.ascontiguousarray(np.asarray(im, dtype))


def points(lat, lon):
    """lat, lon as float64 arrays of the same shape (a ValueError when they differ: a short list never broadcasts or
    pairs a point with another's longitude)."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    if lat.shape != lon.shape:
        raise ValueError(f"staticmaps: {lat.shape} latitudes, {lon.shape} longitudes")
    return lat, lon


def expect(a, shape, dtype, name):
    """a checked to be shape and dtype (the decoded or memory-mapped map), else a ValueError naming it."""
    if tuple(a.shape) != tuple(shape) or a.dtype != np.dtype(dtype):
        raise ValueError(f"staticmaps: {name} is {a.dtype} {tuple(a.shape)}, not {np.dtype(dtype)} {tuple(shape)}")
    return a
