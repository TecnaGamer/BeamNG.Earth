"""tq474 (tq456 slice C, T0 / T1): the store recorder test_store_closure.py runs every entry point under.

Two halves, because neither alone is enough (design-r1 sec. 3, design-r2 sec. 3):
  1. RecDict: a layer's __dict__ replaced by a dict subclass that logs every Python-level write (key path, writer
     file:line, the fault counts moved since the entry point began). A nested dict is wrapped when it is made through
     setdefault (the caller gets the wrapper back). LIMITS (CPython / pyo3): attribute stores (f._x = v), native
     PyDict_SetItem (except range_todo, proxied by EfProxy), nested dicts put with `st[k] = {}` and in-place array
     fills do not reach __setitem__.
  2. so ALSO fingerprint(): a flat {path: digest} of a dict (nested dicts walked, arrays by content), taken before and
     after each entry point: a changed path no logged write explains is an "unattributed" write (itself a finding).
Nothing here imports product code but revisit (the counts)."""
import hashlib
import os
import re
import sys
import threading
import weakref
from collections import OrderedDict

import numpy as np

import revisit

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
_ME = os.path.abspath(__file__)
_ADDR = re.compile(r" at 0x[0-9a-fA-F]+")
_INT = re.compile(r"(?<=[\[(, ])-?\d+(?=[\]),])")
_LOCKS = (type(threading.Lock()), type(threading.RLock()), weakref.ref)


def gen(path):
    """A path with its integer keys as * (one row per memo and key shape, not per feature)."""
    return _INT.sub("*", path)


def site(depth=1):
    """file:line (repo-relative, as store-table.tsv's) of the first frame outside this file."""
    f = sys._getframe(depth)
    while f is not None and os.path.abspath(f.f_code.co_filename) == _ME:
        f = f.f_back
    if f is None:
        return "?"
    return f"{os.path.relpath(os.path.abspath(f.f_code.co_filename), REPO)}:{f.f_lineno}"


class Recorder:
    """Writes logged while an entry point runs (entry is not None); outside one nothing is logged."""

    def __init__(self):
        self.rows, self.entry, self.last = [], None, {}
        self._t0, self.scope, self.writes = None, None, set()

    def begin(self, case, fast_gap, entry):
        self.case, self.fast_gap, self.entry = case, fast_gap, entry
        self._t0 = (threading.get_ident(), revisit.thread_faults(), revisit.thread_lidar_faults(), revisit._faults[0])
        self.writes, self.scope = set(), None

    def end(self):
        self.entry = None

    def moved(self):
        """'ordinary' / 'lidar' (this entry thread's counts moved), 'other-thread' (a fault anywhere since the entry
        began: a pool thread's), or '' (nothing moved)."""
        tid, f0, l0, g0 = self._t0
        if threading.get_ident() == tid:
            if revisit.thread_faults() != f0:
                return "ordinary"
            if revisit.thread_lidar_faults() != l0:
                return "lidar"
        b = self.scope                  # (the entry's own scope: a pool task's faults reach it, not the thread count)
        if b is not None:
            if b.n:
                return "scope"
            if b.lidar:
                return "scope-lidar"
            if b.until is not None:
                return "expiry"
        return "other-thread" if revisit._faults[0] != g0 else ""

    def write(self, path, op, where=None):
        if self.entry is None:
            return
        s = where or site()
        self.writes.add(path)
        self.last[path] = s
        self.rows.append({"site": s, "path": path, "op": op, "moved": self.moved(), "case": self.case,
                          "fast_gap": self.fast_gap, "entry": self.entry,
                          "thread": threading.current_thread().name})

    def wrap(self, feats, role):
        if feats is not None and not isinstance(feats.__dict__, RecDict):
            object.__setattr__(feats, "__dict__", RecDict(feats.__dict__, role + ":", self))
        return feats


class RecDict(dict):
    __slots__ = ("_path", "_rec")

    def __init__(self, src, path, rec):
        dict.__init__(self, src)
        self._path, self._rec = path, rec

    def _sub(self, k):
        return f"{self._path}{k}" if self._path.endswith(":") else f"{self._path}[{k!r}]"

    def __setitem__(self, k, v):
        self._rec.write(self._sub(k), "set")
        dict.__setitem__(self, k, v)

    def setdefault(self, k, d=None):
        if k in self:
            return dict.__getitem__(self, k)
        if type(d) is dict and not d:   # (the memo idiom: the caller writes into what comes back)
            d = RecDict({}, self._sub(k), self._rec)
        self._rec.write(self._sub(k), "setdefault")
        return dict.setdefault(self, k, d)

    def update(self, *a, **kw):
        new = dict(*a, **kw)
        for k in new:
            self._rec.write(self._sub(k), "update")
        dict.update(self, new)

    def pop(self, k, *d):
        if k in self:
            self._rec.write(self._sub(k), "pop")
        return dict.pop(self, k, *d)

    def __delitem__(self, k):
        self._rec.write(self._sub(k), "del")
        dict.__delitem__(self, k)

    def popitem(self):
        self._rec.write(self._path + "[*]", "popitem")
        return dict.popitem(self)

    def clear(self):
        self._rec.write(self._path + "[*]", "clear")
        dict.clear(self)


class RecOD(OrderedDict):
    """roads._FACTS_MEM while recording: a put logged as _FACTS_MEM[<kind>] (the key's second part)."""

    def __init__(self, rec):
        super().__init__()
        self._rec = rec

    def __setitem__(self, k, v):
        kind = k[1] if isinstance(k, tuple) and len(k) > 1 and isinstance(k[1], str) else type(k).__name__
        self._rec.write(f"_FACTS_MEM[{kind}]", "set", site())
        super().__setitem__(k, v)


class EfProxy:
    """fast._ef with range_todo's writes into the dict it is handed logged (a native set_item: no __setitem__)."""

    def __init__(self, ef, rec):
        self._ef, self._rec = ef, rec

    def __getattr__(self, n):
        return getattr(self._ef, n)

    def range_todo(self, raw, near, ids, answers, memo):
        before = set(memo)
        out = self._ef.range_todo(raw, near, ids, answers, memo)
        path = memo._path if isinstance(memo, RecDict) else "?"
        for k in sorted(set(memo) - before):
            self._rec.write(f"{path}[{k!r}]", "native", site())
        return out


def stores(rec, real_store, real_run_store):
    """(revisit.store, roads._run_facts_store) replacements that log a disk write by kind."""
    def store(*a, **k):
        rec.write(f"store:{a[1] if len(a) > 1 else k.get('kind')}", "disk", site())
        return real_store(*a, **k)

    def run_store(*a, **k):
        rec.write("store:runfile", "disk", site())
        return real_run_store(*a, **k)
    return store, run_store


# --- digests and fingerprints ----------------------------------------------------------------------------------

def digest(v):
    h = hashlib.sha256()
    _feed(h, v, 0, set())
    return h.hexdigest()[:20]


def _feed(h, v, d, seen):
    if d > 14:
        h.update(b"<deep>")
    elif v is None or isinstance(v, (bool, int, float, str, bytes, np.generic)):
        h.update(f"{type(v).__name__}:{v!r};".encode())
    elif isinstance(v, np.ndarray):
        h.update(f"nd{v.dtype}{v.shape}".encode())
        if v.dtype == object:
            _feed(h, v.tolist(), d + 1, seen)
        else:
            h.update(np.ascontiguousarray(v).tobytes())
    elif isinstance(v, RecDict) and v._path.endswith(":"):
        h.update(f"<layer {v._path}>".encode())         # (a layer reached from a value: its role, not its memos)
    elif id(v) in seen:
        h.update(b"<cycle>")
    elif isinstance(v, dict):
        seen.add(id(v))
        for k, x in sorted(list(v.items()), key=lambda kv: repr(kv[0])):
            _feed(h, k, d + 1, seen)
            _feed(h, x, d + 1, seen)
    elif isinstance(v, (list, tuple, set, frozenset)):
        seen.add(id(v))
        h.update(f"{type(v).__name__}[".encode())
        for x in (sorted(v, key=repr) if isinstance(v, (set, frozenset)) else v):
            _feed(h, x, d + 1, seen)
        h.update(b"]")
    elif callable(v) or isinstance(v, _LOCKS):
        h.update(f"<{type(v).__name__}>".encode())
    elif isinstance(getattr(v, "__dict__", None), dict):
        seen.add(id(v))
        h.update(f"<{type(v).__name__}>".encode())
        _feed(h, vars(v), d + 1, seen)
    else:                                               # (native objects: LevelLayer etc. by type only)
        h.update(_ADDR.sub("", f"<{type(v).__name__}>").encode())


def fingerprint(d, path=""):
    """{path: digest} of dict d: nested dicts (and tuples holding dicts: Rows) walked, the rest digested."""
    out = {}
    for k, v in list(d.items()):
        p = f"{path}{k}" if (not path or path.endswith(":")) and isinstance(k, str) else f"{path}[{k!r}]"
        if isinstance(v, dict) and not (isinstance(v, RecDict) and v._path.endswith(":")):
            out[p] = "<dict>"
            out.update(fingerprint(v, p))
        elif isinstance(v, tuple) and any(isinstance(x, dict) for x in v):
            for j, x in enumerate(v):
                out.update(fingerprint(x, f"{p}.{j}") if isinstance(x, dict) else {f"{p}.{j}": digest(x)})
        else:
            out[p] = digest(v)
    return out


def changed(before, after):
    return sorted({p for p in after if before.get(p) != after[p]} | {p for p in before if p not in after})


def unattributed(paths, writes):
    """paths no logged write explains (a write at the path or at one of its parents / children)."""
    return [p for p in paths if not any(p == w or p.startswith(w + "[") or p.startswith(w + ".")
                                        or w.startswith(p + "[") for w in writes)]


def files(root):
    """{relative path: sha256} of every file under root (the revisit cache: cellfacts, run files, plans)."""
    out = {}
    for dp, _dn, fn in os.walk(root or ""):
        for n in fn:
            fp = os.path.join(dp, n)
            with open(fp, "rb") as fh:
                out[os.path.relpath(fp, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def write_tsv(path, header, rows):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\t".join(header) + "\n")
        for r in sorted(set(tuple(str(x).replace("\t", " ") for x in r) for r in rows)):
            fh.write("\t".join(r) + "\n")
