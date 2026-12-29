"""The short form of a merged plan set (grading._Planner._plan_set) that was not read lately (grading._fit_plan_sets).

A set's PlanPack is ~200 bytes a segment (~94 with its near empty arrays packed, PlanPack._keep) and most of it repeats:
the cutting walls of a road without one (NaN), a road's width, id and rank on each of its segments, a segment's end that
is the next one's start. 15 sets held 145 MB of arrays in a Yokohama road worker, and fewer sets kept were merged again and
again (one viaduct tile reads 39 in turn, 2026-12-23). So the sets read last stay as they are (HOT_MB), the others keep each
array as its runs of equal rows; read again, the arrays are made back from them, the same bits (compared as bits: NaN and -0.0 too).
What a pack only remembers (DERIVED) is left out: made again when it is asked for."""
import numpy as np

HOT_MB = 40.0               # MB of a process's sets kept as they are, the last read ones (at most half its cap)
MIN_BYTES = 4096            # an array under this stays as it is
SMALL = "_small"            # PlanPack's packed arrays, a dict of its own
DERIVED = ("_batter_window", "_ext")    # (_Planner._batter_window's last one, PlanPack.batter_rows' extents)
_UINT = {1: np.uint8, 4: np.uint32, 8: np.uint64}


def _bits(a):
    """a's rows as unsigned integers (rows, columns), or None for a type or shape not kept this way."""
    if not isinstance(a, np.ndarray) or a.ndim not in (1, 2) or not a.flags.c_contiguous or a.nbytes < MIN_BYTES \
            or a.dtype.kind not in "fiub" or a.dtype.itemsize not in _UINT:
        return None
    return a.view(_UINT[a.dtype.itemsize]).reshape(len(a), -1)


def _runs(b):
    """(first row of each run of equal rows, its length) of b."""
    new = np.ones(len(b), bool)
    new[1:] = (b[1:] != b[:-1]).any(1) if b.shape[1] > 1 else b[1:, 0] != b[:-1, 0]
    at = np.flatnonzero(new)
    return at, np.diff(np.append(at, len(b)))


class Packed:
    """A PlanPack in its short form: whole() gives it back."""

    __slots__ = ("cls", "rest", "arrays", "nbytes", "small")

    def __init__(self, pack):
        # (a copy: another thread can keep the pack's slopes on it meanwhile, grading._batter_window)
        self.cls, d = type(pack), dict(pack.__dict__)
        for name in DERIVED:
            d.pop(name, None)
        self.rest, self.arrays, self.nbytes = {}, {}, 0
        # (PlanPack._small's arrays by the same rules, as (_small, name))
        small = d.pop("_small", None)
        self.small = small is not None
        d.update(((SMALL, k), v) for k, v in (small or {}).items())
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
                elif name in ("nb", (SMALL, "nb")) and a.dtype.kind == "i":
                    # (a segment goes on into the next and from the one before: its number taken off)
                    c = b - _count(len(b), b.dtype)
                    at, n = _runs(c)
                    how = ("count", a.dtype, n.astype(np.int32), c[at])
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
                    a += _count(len(a), a.dtype)
                    a = a.view(start)
            out[name] = a
        if self.small:
            small = {k: out.pop(k) for k in [k for k in out if type(k) is tuple]}
            out[SMALL] = {k[1]: v for k, v in small.items()}
        pack = self.cls.__new__(self.cls)
        pack.__dict__.update(out)
        return pack


def _count(n, dtype):
    return (2 * np.arange(n, dtype=np.uint64)).astype(dtype)[:, None]


def nbytes(pack):
    """Bytes pack holds (a PlanPack or its short form: both count their packed arrays too)."""
    return getattr(pack, "nbytes", 0)
