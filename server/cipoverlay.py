"""Local, one-level view of a regional pack. No file names in the index.

The first bytes are MAGIC, HEADER (target index size and number of rows),
the unmodified target bake index, a ROW per record in payload order, then
any literal records. ROW contains physical offset, record length, inline
header size and replacement header. LITERAL rows live here. Other rows
read from one immutable hard link to the original pack beside this file.
Consumers still check each ordinary CIP record's identity and digest.
"""
import os
import stat
import struct

MAGIC = b"BNGELINK1\n"
HEADER = struct.Struct("<II")
ROW = struct.Struct("<QIB40s")
LITERAL = 255
MAX_INDEX = 32 << 20
MAX_RECORD = 64 << 20
MAX_SIZE = 4 << 30
MAX_ROWS = 200000


def backing(path):
    return os.fspath(path) + ".base"


def _read(f, size):
    data = f.read(size)
    if len(data) != size:
        raise ValueError("short regional overlay")
    return data


class Overlay:
    def __init__(self, f, path, limit=MAX_INDEX):
        """Read after MAGIC. Bound both physical and logical lengths."""
        n, count = HEADER.unpack(_read(f, HEADER.size))
        if not 0 < n <= min(MAX_INDEX, limit) or not 0 < count <= MAX_ROWS:
            raise ValueError("bad overlay dimensions")
        self.index = _read(f, n)
        table = _read(f, count * ROW.size)
        end = f.tell()
        physical = os.fstat(f.fileno()).st_size
        st = os.lstat(backing(path))
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= MAX_SIZE:
            raise ValueError("invalid overlay backing file")
        self.backing_id = st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns
        self.rows = {}
        for offset, length, cut, header in ROW.iter_unpack(table):
            if not 0 < length <= MAX_RECORD or n + length > MAX_SIZE:
                raise ValueError("invalid overlay length")
            if cut == LITERAL:
                if offset != end or offset + length > physical:
                    raise ValueError("invalid literal")
                end += length
            elif cut not in (0, 32, 40) or length <= cut or offset + length > st.st_size:
                raise ValueError("invalid base range")
            self.rows[n] = offset, length, cut, header[:cut] if cut != LITERAL else b""
            n += length
        if end != physical:
            raise ValueError("unexpected overlay payload")
        self.size = n

    def locate(self, position, length):
        row = self.rows.get(position)
        if row is None or row[1] != length:
            raise ValueError("overlay range does not match index")
        return row

    def available(self, path, position, length):
        _, _, cut, _ = self.locate(position, length)
        if cut == LITERAL:
            return True
        st = os.lstat(backing(path))
        return stat.S_ISREG(st.st_mode) and self.backing_id == (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)

    def get(self, path, position, length, *, prefix=None):
        offset, _, cut, head = self.locate(position, length)
        if prefix is not None:
            if not 0 <= prefix <= length:
                raise ValueError("invalid regional prefix")
            if prefix <= len(head):
                return head[:prefix]
            length = prefix
        with open(path if cut == LITERAL else backing(path), "rb") as f:
            f.seek(offset + len(head))
            return head + _read(f, length - len(head))
