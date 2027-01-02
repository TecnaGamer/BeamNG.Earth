"""Optional, local-only grading instructions. One indexed bake container,
one native BCIP array section per completed plan. No per-cell extraction."""
from functools import lru_cache
import hashlib
import os
import struct

import bakepack
import cip
import mapcells

FILE = "cip-plans.cipp"
META = {"cip_plans": 1}
MAX_INDEX = 8 << 20
MAX_CELL = 32 << 20
SECTION = "plans"


def digest(identity, data):
    h = hashlib.sha256(identity.encode("ascii"))
    h.update(data)
    return h.digest()


def decode(key, data):
    sections = cip.cell_sections(data)
    if (len(sections) != 1 or sections[0][:2] != (SECTION, "A")
            or not 0 < sections[0][2] <= MAX_CELL):
        raise ValueError("invalid plan section")
    arrays = cip.decode_cell(mapcells.CellKey(*key), data, [SECTION])[SECTION]
    if sum(a.nbytes for a in arrays.values()) > MAX_CELL:
        raise ValueError("oversize plan")
    # Plan instances may be edited by the caller. As with np.load, each
    # restoration must own writable buffers, never shared decoded storage.
    return {k: a.copy() for k, a in arrays.items()}


@lru_cache(maxsize=4)
def _index(path, inode, size, mtime):
    pack = bakepack.Pack(path, max_index=MAX_INDEX, regional=True)
    if pack.meta != META or not isinstance(pack.items, dict):
        raise ValueError("not a local plan pack")
    pack.checked = {}       # identity -> was its digest right at the last read (the probes' answer)
    return pack


def _record(pack, identity):
    """The record when its digest binds it to identity, else None; remembered for the probes."""
    record = pack.get(identity)
    ok = pack.checked[identity] = record is not None and digest(identity, record[32:]) == record[:32]
    return record if ok else None


def lookup(cache_dir, identity, key, *, probe=False):
    """A replaced, damaged or missing pack is a miss. A digest binds each payload
    to its exact input identity. probe (has()): the digest checked once per
    process and pack, nothing decoded, so a damaged plan is not promised."""
    path = os.path.join(cache_dir, bakepack.SUBDIR, FILE)
    try:
        st = os.stat(path)
        pack = _index(path, st.st_ino, st.st_size, st.st_mtime_ns)
        if identity not in pack.items:
            return None
        off, length = pack.items[identity]
        if (type(off) is not int or type(length) is not int or off < 0
                or not 32 < length <= MAX_CELL + 32
                or not pack.contains(off, length, st.st_size, probe=probe)):
            return None
        if probe:
            ok = pack.checked.get(identity)
            return (_record(pack, identity) is not None if ok is None else ok) or None
        record = _record(pack, identity)
        if record is not None:
            return decode(key, record[32:])
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RuntimeError, struct.error):
        pass
    return None
