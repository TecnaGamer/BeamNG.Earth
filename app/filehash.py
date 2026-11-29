"""SHA-256 of files and folder trees, kept between starts.

Every launcher start asks two questions of the disk: is the mod in the game's folder the one in this one (``install.py``
fingerprints both trees), and are the mod's DDS textures the ones this version makes (``modtextures.py`` hashes every
installed one). Read again, that is hundreds of megabytes each start.

A file's digest is therefore remembered with the stamp that proves it is still the file's: its size and its
modification time in nanoseconds. A file whose stamp matches is not read again; anything else is hashed and its stamp
replaced. The cache is one small JSON in the launcher's data folder, written atomically at the end of the start (a
concurrent writer loses only its own additions, never a correct digest). A missing, unreadable or stale cache costs
one cold start, never a wrong answer: the entry's stamp is checked before it is used.
"""
import hashlib
import json
import os
import tempfile
import threading

NAME = "file-hashes.json"
_lock = threading.Lock()
_cache = None            # {abs path: [size, mtime_ns, digest]}
_used = None             # the paths this process asked about (the rest is dropped when the cache is written)


def _data_dir():
    try:
        import apppaths
        return apppaths.data_dir()
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth")


def _path(folder=None):
    return os.path.join(folder or _data_dir(), NAME)


def _load(folder=None):
    global _cache, _used
    if _cache is not None:
        return _cache
    _cache, _used = {}, set()
    try:
        with open(_path(folder), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, list) and len(v) == 3 and isinstance(v[2], str):
                    _cache[k] = v
    except (OSError, ValueError):
        pass
    return _cache


def sha256_file(path, folder=None):
    """The file's SHA-256 (hex), from the cache when its size and modification time are unchanged."""
    key = os.path.abspath(path)
    st = os.stat(key)
    stamp = [st.st_size, st.st_mtime_ns]
    with _lock:
        cache = _load(folder)
        hit = cache.get(key)
        if hit is not None and hit[0] == stamp[0] and hit[1] == stamp[1]:
            _used.add(key)
            return hit[2]
    with open(key, "rb") as f:            # (one read: the mod's files are small, and a chunk loop cost more than it saved)
        digest = hashlib.sha256(f.read()).hexdigest()
    with _lock:
        cache[key] = [stamp[0], stamp[1], digest]
        _used.add(key)
    return digest


def tree_digest(root, skip=(), folder=None):
    """One SHA-256 (hex) of a folder: its relative paths and each file's own digest, in walk order.

    ``skip`` holds the relative, '/'-separated paths left out (the files an install generates, which differ between
    the source tree and the installed copy by design). The answer is the same digest the walk has always given.
    """
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if rel in skip:
                continue
            h.update(rel.encode())
            h.update(bytes.fromhex(sha256_file(full, folder)))
    return h.hexdigest()


def save(folder=None):
    """Write the cache (atomically). Entries this start did not ask about are dropped: no folder grows forever."""
    global _cache, _used
    with _lock:
        if _cache is None:
            return
        cache, used = _cache, _used
        kept = {k: v for k, v in cache.items() if k in used}
        _cache, _used = kept, set()
    path = _path(folder)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".hashes-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(kept, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except (OSError, UnboundLocalError):
            pass


def clear(folder=None):
    """Forget every digest (a cold start; the tests' clean slate)."""
    global _cache, _used
    with _lock:
        _cache, _used = {}, set()
    try:
        os.remove(_path(folder))
    except OSError:
        pass
