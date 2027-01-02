"""Large finished road files shared by a local revisit record and game slots.

The pack owns a bounded list of numbered neighbours. File names from the
record are never used as cache paths. A race, a pruned file or an edit
invalidates the record. Live links only ever get replaced, never patched.
"""
import hashlib
import os
import re
import stat
import uuid

import staging

MIN_BYTES = 32 * 1024
MAX_BYTES = 32 * 1024 * 1024
MAX_FILES = 12
SUFFIX = ".roadasset"


def eligible(name):
    return isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_@.-]{1,160}\.(?:cdae|dds)", name) is not None


def _path(record, index):
    return f"{record[:-4]}.{index}{SUFFIX}"


def _read(path, size):
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError("not a regular file")
    with open(path, "rb") as f:
        if os.fstat(f.fileno()).st_size != size:
            raise ValueError("changed file length")
        return f.read(size + 1)


def _link(src, dst, data, *, cache=False):
    # Only link to a unique, unopened name. A failed or interrupted link
    # must never be truncated by the next writer using the usual .tmp.
    folder = os.path.dirname(dst if cache else staging.tmp_for(dst))
    tmp = os.path.join(folder, "asset_" + uuid.uuid4().hex + ".tmp")
    try:
        os.link(src, tmp, follow_symlinks=False)
        try:
            if _read(tmp, len(data)) != data:
                return False
            if cache:
                os.replace(tmp, dst)
            else:
                staging.replace(tmp, dst)
        finally:
            # POSIX rename is a no-op when both names are already linked.
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        return True
    except (OSError, ValueError, NotImplementedError):
        return False


class Asset(bytes):
    """Keeps the ordinary bytes interface, including the cross-volume fallback."""
    def __new__(cls, data, path):
        obj = super().__new__(cls, data)
        obj.path = path
        return obj

    def place(self, path):
        return _link(self.path, path, self)


def keep(record, blobs, sources):
    """sources: eligible outputs and optional private files, never leased game files."""
    linked = {}
    for name in sorted(sources):
        data = blobs.get(name)
        if not eligible(name) or not isinstance(data, bytes) or not MIN_BYTES <= len(data) <= MAX_BYTES:
            continue
        path = _path(record, len(linked))
        src = sources[name]
        if src:
            if not _link(src, path, data, cache=True):
                continue
        else:
            # Generated in memory. Make the first file here and link it
            # into the session instead of writing a second compressed copy.
            tmp = path + "." + uuid.uuid4().hex + ".tmp"
            try:
                with open(tmp, "xb") as f:
                    f.write(data)
                os.replace(tmp, path)
            finally:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
        linked[name] = [len(data), hashlib.sha256(data).hexdigest()]
        blobs[name] = Asset(data, path)
        if len(linked) == MAX_FILES:
            break
    return linked


def restore(record, blobs, meta):
    """Validate all files before the caller can publish even the first one."""
    links = meta.get("assets")
    if not isinstance(links, dict) or not 0 < len(links) <= MAX_FILES or list(links) != meta.get("side"):
        return False
    try:
        for index, (name, (size, digest)) in enumerate(links.items()):
            if (not eligible(name) or name in blobs or type(size) is not int
                    or not MIN_BYTES <= size <= MAX_BYTES):
                return False
            path = _path(record, index)
            data = _read(path, size)
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                return False
            blobs[name] = Asset(data, path)
            if os.lstat(path).st_nlink == 1:
                os.utime(path, None, follow_symlinks=False)
    except (OSError, ValueError, TypeError, NotImplementedError):
        return False
    return True

def seed_skin(private, out_dir, name):
    """Match skin_blob's immutable name. Never alter a file in a live slot."""
    try:
        src = os.path.join(private, name)
        st = os.lstat(src)
        if not stat.S_ISREG(st.st_mode) or not MIN_BYTES <= st.st_size <= MAX_BYTES:
            return
        with open(src, "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        stem, ext = name.rsplit(".", 1)
        dst = os.path.join(out_dir, f"{stem}_{digest}.{ext}")
        # This private tree is owned by the worker. Nothing edits it again.
        os.link(src, dst, follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass  # existing, different volume, or no links: native publication
