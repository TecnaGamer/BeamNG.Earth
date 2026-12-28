"""A build's private scratch folder, and the sweep of the ones a killed process left (from PR #1662).

owned(prefix, parent) is tempfile.TemporaryDirectory with an owner: "<folder>.own" beside it (beside, not in it: some
builds publish every file of the folder) is OS-locked until the folder is removed. sweep(parent) takes a folder only when
that lock is free, so never one a live process of any server works in, however long its build runs. No PID test (it means
nothing in another PID namespace) and no age alone: a folder's time does not move while its files are written."""
from contextlib import contextmanager
import logging
import os
import re
import shutil
import tempfile
import time

import xproc

PREFIXES = (".roadsg-", ".rskin-", ".late-")
OWN = ".own"
AGE_S = 600.0               # s: an owner file younger than this is left (its process may be between making and locking it)
UNOWNED_S = 86400.0         # s: a folder without one (an older version's) goes once nothing in it changed for this long
SHARED_AGE_S = 3600.0       # s: a file left in a shared scratch folder (sweep_files) goes after this long
log = logging.getLogger("earthd.scratchdir")


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def hold(prefix, parent=None):
    """A new private folder in parent (None: the system's temporary folder) and the function that removes it:
    (folder, release). Without a lock (a file system without them) it works the same: its owner file is not kept, and a
    sweep goes by UNOWNED_S."""
    d = tempfile.mkdtemp(prefix=prefix, dir=parent)
    own, fd = d + OWN, None
    try:
        fd = os.open(own, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o644)
        if not xproc._try_lock(fd):
            os.close(fd)
            fd = None
            _remove(own)
    except OSError:
        pass

    def release():
        shutil.rmtree(d, ignore_errors=True)    # (Windows: a file still read by a scanner; the sweep takes the rest)
        if fd is not None:
            xproc._unlock(fd)
        if not os.path.isdir(d):
            _remove(own)
    return d, release


@contextmanager
def owned(prefix, parent):
    """A new private folder in parent, removed at the end."""
    d, release = hold(prefix, parent)
    try:
        yield d
    finally:
        release()


def _newest(d):
    """The latest change of folder d or anything in it (time.time() when something cannot be read: left alone)."""
    out = os.lstat(d).st_mtime

    def fail(e):
        raise e
    for base, dirs, names in os.walk(d, onerror=fail):
        for n in (*dirs, *names):
            out = max(out, os.lstat(os.path.join(base, n)).st_mtime)
    return out


def _orphan(d, now):
    """Is private folder d one no process works in any more?"""
    own = d + OWN
    try:
        fd = os.open(own, os.O_RDWR)
    except FileNotFoundError:
        try:
            return now - _newest(d) > UNOWNED_S
        except OSError:
            return False
    except OSError:
        return False
    try:
        if now - os.fstat(fd).st_mtime < AGE_S:
            return False
        free = xproc._try_lock(fd)
    except OSError:
        return False
    finally:
        os.close(fd)            # (the lock, when had, goes with it)
    return free


def sweep(parent, remove=None, now=None, prefixes=PREFIXES):
    """The private folders (of prefixes) in parent whose process is gone, removed with remove(path) (default: in place). -> how many."""
    now = time.time() if now is None else now
    ours = re.compile("(?:%s)[a-z0-9_]{8}" % "|".join(map(re.escape, prefixes)))      # (tempfile's names)
    remove = remove or (lambda p: shutil.rmtree(p, ignore_errors=True))
    try:
        with os.scandir(parent) as it:
            found = {de.name: de.is_dir(follow_symlinks=False) for de in it if de.name.startswith(prefixes)}
    except OSError:
        return 0
    n = 0
    for name, is_dir in found.items():
        path = os.path.join(parent, name)
        if is_dir and ours.fullmatch(name):
            if _orphan(path, now):
                remove(path)
                if not os.path.isdir(path):
                    _remove(path + OWN)
                    n += 1
        elif not is_dir and name.endswith(OWN) and ours.fullmatch(name[:-len(OWN)]) and \
                name[:-len(OWN)] not in found and _orphan(path[:-len(OWN)], now):
            _remove(path)       # (its folder is gone already)
    return n


def sweep_files(d, now=None):
    """The files killed builds left in shared scratch folder d (each build removes its own), SHARED_AGE_S untouched."""
    now = time.time() if now is None else now
    n = 0
    try:
        with os.scandir(d) as it:
            old = [de.path for de in it if de.is_file(follow_symlinks=False)
                   and now - de.stat(follow_symlinks=False).st_mtime > SHARED_AGE_S]
    except OSError:
        return 0
    for p in old:
        try:
            os.remove(p)
            n += 1
        except OSError:
            pass
    return n
