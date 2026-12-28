"""The merged plan sets a planning region keeps (grading._Planner._plan_set), the ones not read lately in a shorter form.

A set's PlanPack is ~200 bytes a segment and most of it repeats: the cutting walls of a road without one (NaN), a road's
width, id and rank on each of its segments, a segment's end that is the next one's start. 15 sets held 145 MB of
arrays in a Yokohama road worker, 48 were kept whatever their size, and fewer were merged again and again (one viaduct tile
reads 39 in turn, 2026-12-23). So the sets read last stay as they are (HOT_MB), the others keep each array as its runs
of equal rows; read again, the arrays are made back from them, the same bits (compared as bits: NaN and -0.0 too)."""
import numpy as np

HOT_MB = 40.0               # MB of sets kept as they are, the last read ones
MIN_BYTES = 4096            # an array under this stays as it is


def _bits(a):
    """a's rows as unsigned integers (rows, columns), or None for a type or shape not kept this way."""
    if not isinstance(a, np.ndarray) or a.ndim not in (1, 2) or not a.flags.c_contiguous or a.nbytes < MIN_BYTES \
            or a.dtype.kind not in "fiub" or a.dtype.itemsize not in (1, 8):
        return None
    return a.view(np.uint8 if a.dtype.itemsize == 1 else np.uint64).reshape(len(a), -1)


def _runs(b):
    """(first row of each run of equal rows, its length) of b."""
    new = np.ones(len(b), bool)
    new[1:] = (b[1:] != b[:-1]).any(1) if b.shape[1] > 1 else b[1:, 0] != b[:-1, 0]
    at = np.flatnonzero(new)
    return at, np.diff(np.append(at, len(b)))


class Packed:
    """A PlanPack in its short form: whole() gives it back."""

    __slots__ = ("cls", "rest", "arrays", "nbytes")

    def __init__(self, pack):
        # (a copy: another thread can keep the pack's slopes on it meanwhile, grading._batter_window)
        self.cls, d = type(pack), dict(pack.__dict__)
        self.rest, self.arrays, self.nbytes = {}, {}, 0
        for name, a in d.items():
            how = None
            b = _bits(a)
            if b is not None:
                start = {"b": "a", "zb": "za"}.get(name)
                s = _bits(d.get(start)) if start else None
                if s is not None and s.shape == b.shape and s.dtype == b.dtype:
                    # (a segment's end: the next one's start but at a road's end)
                    at = np.flatnonzero(np.append((b[:-1] != s[1:]).any(1), True))
                    how = ("next", start, at.astype(np.int32), a[at])
                elif name == "nb" and a.dtype == np.int64:
                    # (a segment goes on into the next and from the one before: its number taken off)
                    c = b - _count(len(b))
                    at, n = _runs(c)
                    how = ("count", None, n.astype(np.int32), c[at])
                else:
                    at, n = _runs(b)
                    how = ("runs", None, n.astype(np.int32), a[at])
                size = how[2].nbytes + how[3].nbytes
                if size > 0.7 * a.nbytes:
                    how = None
            if how is None:
                self.rest[name] = a
                self.nbytes += getattr(a, "nbytes", 0)
            else:
                self.arrays[name] = how
                self.nbytes += size

    def whole(self):
        out = dict(self.rest)
        # (the "next" ones last: they are made from their start's whole array, whatever the order of the pack's names)
        for name, (kind, start, n, v) in sorted(self.arrays.items(), key=lambda kv: kv[1][0] == "next"):
            if kind == "next":
                s = out[start]
                a = np.empty(s.shape, s.dtype)
                a[:-1] = s[1:]
                a[n] = v
            else:
                a = np.repeat(v, n, axis=0)
                if kind == "count":
                    a += _count(len(a))
                    a = a.view(np.int64)
            out[name] = a
        pack = self.cls.__new__(self.cls)
        pack.__dict__.update(out)
        return pack


def _count(n):
    return (2 * np.arange(n, dtype=np.uint64))[:, None]


def nbytes(pack):
    return pack.nbytes if type(pack) is Packed else sum(getattr(v, "nbytes", 0) for v in list(pack.__dict__.values()))


def read(memo, mk, lock):
    """memo's (plans, pack) under mk, now its last read one, or None."""
    with lock:
        hit = memo.pop(mk, None)
        if hit is not None:
            memo[mk] = hit          # (the last read, the last dropped)
    if hit is None or type(hit[1]) is not Packed:
        return hit
    out = (hit[0], hit[1].whole())
    with lock:
        if memo.get(mk) is hit:
            memo[mk] = out
    shorten(memo, lock)
    return out


def shorten(memo, lock):
    """memo's sets past the last read HOT_MB of them put in their short form (the last read one never)."""
    held, old = 0, []
    with lock:
        for k, (mk, got) in enumerate(reversed(list(memo.items()))):
            pack = got[1]
            if type(pack) is Packed or not hasattr(pack, "__dict__"):
                continue
            held += nbytes(pack)
            if k and held > HOT_MB * 1e6:
                old.append((mk, got))
    for mk, got in old:
        short = (got[0], Packed(got[1]))
        with lock:
            if memo.get(mk) is got:
                memo[mk] = short
