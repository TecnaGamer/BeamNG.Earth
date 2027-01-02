"""A small set of recent, immutable game files under the existing block cache budget.

No keys refer to a location. Only reuse an encoder's exact input and check
the bytes of the linked inode before publishing it. Game and cache writers
replace names atomically. Pruning a link never retires a game's file.
"""
import hashlib
import os
import re
import stat
import uuid

import staging

_root = None
_LIMITS = {"height": (32, 3 << 20), "terrain": (32, 4 << 20), "mask": (128, 128 << 10),
           "building": (128, 1 << 20)}


def configure(cache):
    global _root
    _root = None
    if cache and staging.ADAPTIVE and staging.REUSE:
        import blockcache
        if blockcache._on() and blockcache.max_mb() > 0:
            _root = blockcache.folder(cache)


def enabled(path):
    return _root and staging.ADAPTIVE and staging.REUSE and staging.staging_dir(path)


def _digest(path, limit):
    if not stat.S_ISREG(os.lstat(path).st_mode):
        return None
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        if 0 < size <= limit:
            data = f.read(size + 1)
            if len(data) == size:
                return hashlib.sha256(data).hexdigest()


def _restore(folder, prefix, names, path, limit):
    for name in names:
        if not name.startswith(prefix) or not name.endswith(".b"):
            continue
        # Never link to the normal staging name. A crash could leave that
        # name pointing into the cache when the native writer truncates it.
        tmp = os.path.join(os.path.dirname(staging.tmp_for(path)), "linked_" + uuid.uuid4().hex + ".tmp")
        os.link(os.path.join(folder, name), tmp, follow_symlinks=False)
        try:
            digest = _digest(tmp, limit)
            if digest and name == prefix + digest + ".b":
                staging.replace(tmp, path)
                return True
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
    return False


def publish(kind, path, key, write):
    """Call write(tmp) on a miss. Only retain a hard link, never a copy."""
    slots, limit = _LIMITS[kind]
    folder = os.path.join(_root, f"output-{kind}-{int(key[:2], 16) % slots}")
    prefix = key + "-"
    try:
        os.makedirs(folder, exist_ok=True)
        names = os.listdir(folder)
        if _restore(folder, prefix, names, path, limit):
            return
    except (OSError, NotImplementedError):
        names = []
    # Also give misses a unique name. A crash between link and rename
    # must never leave a shared inode at a writer's reusable staging path.
    tmp = os.path.join(os.path.dirname(staging.tmp_for(path)), "output_" + uuid.uuid4().hex + ".tmp")
    try:
        write(tmp)
        try:
            digest = _digest(tmp, limit)
            if not digest:
                raise ValueError("uncacheable output")
            name = prefix + digest + ".b"
            # Retire old slot entries. Concurrent writers may coexist until
            # the next miss or the block cache's normal size/age pruning.
            for old in names:
                if re.fullmatch(r"[0-9a-f]{64}-[0-9a-f]{64}\.b", old):
                    try:
                        os.unlink(os.path.join(folder, old))
                    except FileNotFoundError:
                        pass
            os.link(tmp, os.path.join(folder, name), follow_symlinks=False)
        except (OSError, NotImplementedError, ValueError):
            pass
        staging.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass

def building(path, data):
    """Share exact skyline and far building bytes, even for a provisional tile.

    No geometry or source checks are skipped. Only the file write is saved.
    """
    def write(tmp):
        with open(tmp, "wb") as f:
            f.write(data)

    if 32768 <= len(data) <= _LIMITS["building"][1]:
        publish("building", path, hashlib.sha256(data).hexdigest(), write)
    else:
        with staging.staged_write(path) as tmp:
            write(tmp)
