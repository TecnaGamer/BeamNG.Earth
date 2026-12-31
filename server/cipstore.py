"""Optional local storage for small CIP cells arriving together in a BNWT range.

The stored bytes are still the original, individually compressed BCIP records. Use
earthfast's tile pack codec for the directory. One publisher per immutable z12
pack wins, late arrivals and unsupported filesystems use ordinary .cip files.
Never rewrite an old pack just to add a cell. The ordinary cache sees a z/x/y
path, so an area or route touching any child protects the whole pack.
"""
from functools import lru_cache
import hashlib
import os
import struct
import tempfile
import time

import fast
import pmtiles
import tilepack

K = 2
ZOOM = 14
PARENT = ZOOM - K
SUFFIX = ".cips1"
MAX_CELL = 32 << 10
MAX_PACK = (MAX_CELL << (2 * K)) + 1024


class Store:
    def __init__(self, directory, release, build):
        self.root = os.path.join(directory, "tiles", str(PARENT))
        self.identity = f"cips1/{release}/{build}/".encode()
        # Bounded per reader (at most 8 MiB of BCIP payloads). Still stat on
        # each lookup so a pruning pass immediately makes a pack a miss.
        self._load = lru_cache(maxsize=16)(self._read_file)
        self.bad = set()

    def path(self, px, py):
        return os.path.join(self.root, str(px), f"{py}{SUFFIX}")

    def read(self, px, py):
        path = self.path(px, py)
        try:
            st = os.stat(path)
            # A same-size rewrite within one filesystem timestamp tick can
            # otherwise hide damage in the LRU. Verify very recent files afresh.
            read = self._load if time.time_ns() - st.st_mtime_ns > 20_000_000 else self._read_file
            return read(path, px, py, st.st_size, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
        except (OSError, ValueError):
            return {}

    def _read_file(self, path, px, py, length, inode, mtime, ctime):
        # inode and mtime are part of the cache key. Never cache I/O failures.
        if not 36 < length <= MAX_PACK:
            return {}
        with open(path, "rb") as f:
            checksum, body = f.read(32), f.read(MAX_PACK)
        if len(body) + 32 != length or hashlib.sha256(self.identity + body).digest() != checksum:
            return {}
        size, = struct.unpack_from("<I", body)
        if size > MAX_PACK:
            return {}
        body = fast._ef.zstd_unpack(body[4:], size) if size else body[4:]
        if body[:8] != tilepack.MAGIC + bytes((tilepack.VERSION, K, ZOOM, 0)):
            return {}
        z, x, y, k, cells = tilepack.parse(body)
        if (z, x, y, k) != (ZOOM, px, py, K) or any(len(b) > MAX_CELL for b in cells.values()):
            return {}
        return cells

    def containing(self, key):
        (_, px, py), _ = tilepack.pack_of(*key, K)
        return self.path(px, py)

    def members(self, px, py):
        for i in self.read(px, py):
            yield tilepack.tile_at(ZOOM, px, py, K, i)

    def get(self, z, x, y):
        (_, px, py), i = tilepack.pack_of(z, x, y, K)
        if (z, x, y) not in self.bad:
            return self.read(px, py).get(i)

    def missing(self, keys, loose_path):
        """Check directory membership once per parent for a prefetch sweep."""
        groups = {}
        for key in keys:
            (_, px, py), i = tilepack.pack_of(*key, K)
            groups.setdefault((px, py), []).append((key, i))
        out = []
        for (px, py), group in groups.items():
            cells = self.read(px, py)
            for key, i in group:
                if (i not in cells or key in self.bad) and not os.path.exists(loose_path(*key)):
                    out.append(key)
        return out

    def _publish(self, px, py, cells):
        path = self.path(px, py)
        if not os.path.exists(path):
            body = tilepack.build(ZOOM, px, py, K, cells)
            # Nearby cells can contain identical compressed strings. Keep an outer
            # frame only if it pays for the extra decompression on a cold read.
            packed = fast._ef.zstd_pack(body, 1)
            if len(packed) * 100 <= len(body) * 95:
                body = struct.pack("<I", len(body)) + packed
            else:
                body = struct.pack("<I", 0) + body
            os.makedirs(os.path.dirname(path), exist_ok=True)
            f = tempfile.NamedTemporaryFile(dir=os.path.dirname(path), suffix=".tmp", delete=False)
            try:
                with f:
                    f.write(hashlib.sha256(self.identity + body).digest() + body)
                os.link(f.name, path)  # atomic create-if-absent, never displace another process
                return cells
            except FileExistsError:
                pass
            finally:
                try:
                    os.unlink(f.name)
                except FileNotFoundError:
                    pass
        return self.read(px, py)

    def save(self, records, loose_path):
        """One bounded range at a time. Empty markers and large cells stay directly addressable."""
        groups = {}
        for key, data in records:
            if not data or len(data) > MAX_CELL:
                pmtiles._write(loose_path(*key), data)
                continue
            (_, px, py), i = tilepack.pack_of(*key, K)
            groups.setdefault((px, py), {})[i] = data
        for (px, py), cells in groups.items():
            kept = {}
            if len(cells) > 1:
                try:
                    kept = self._publish(px, py, cells)
                except OSError:
                    pass  # e.g. removable storage without hard links
            for i, data in cells.items():
                key = tilepack.tile_at(ZOOM, px, py, K, i)
                if kept.get(i) != data or key in self.bad:
                    pmtiles._write(loose_path(*key), data)
