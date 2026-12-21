"""The decisions builder's join witness (tq557 PLAN-v6 4.2): what each roads join of a cell read, so that the builder
pairs a plan only with the digest of the inputs it was made from. Off unless BNGE_JOIN_WITNESS=<attempt folder> (read
once, at import): players never set it, and then nothing here runs but the callers' `if joinwit.ON`.

A context is opened round a cell's joins on the thread that runs them (begin) and closed by end, which appends one
line to <attempt>/wit/<pid>.jsonl ({cell, full, role, good, parts: {name: [value, via]}, qids, poison}) and returns
a Wit. The stack is per thread and only serves joins made synchronously on it (a lane_context neighbour read nests its
own context inside the decode's): nothing crosses an executor through it; a decode's Wit travels on its layer object
(mapdata._decoded_layer: f.__dict__["_bnge_wit"]).
- note(cell, name, value, via, ref, qids): a join site's read, into the innermost context of that cell (none: dropped).
  value None: the part was not to be had (the line is not good). The same name noted again with another [value, via]
  poisons the context ("renote").
- poison(reason): the innermost context (roadlanes' geometry read that raised: "geometry"); the builder keeps no
  record of a cell with any poisoned line.
- close_file(): the last line {"end": <lines>} at a worker's clean exit (a file without it fails the attempt)."""
import json
import os
import threading

DIR = os.environ.get("BNGE_JOIN_WITNESS", "").strip()
ON = bool(DIR)

_tl = threading.local()
_lock = threading.Lock()
_file = None            # (pid, open file, lines written)


class Wit:
    """A closed context: cell ("z/x/y"), full (a decode: True; a lane_context read: False), good, parts ({name:
    [value, via]}), refs ({name: the shard object the join read}), qids ({name: the join-time way ids}), poison."""
    __slots__ = ("cell", "full", "good", "parts", "refs", "qids", "poison")

    def __init__(self, cell, full, good, parts, refs, qids, poison):
        self.cell, self.full, self.good, self.parts = cell, full, good, parts
        self.refs, self.qids, self.poison = refs, qids, poison

    def __repr__(self):
        return f"Wit({self.cell}, good={self.good}, parts={self.parts}, poison={self.poison})"


class Ctx:
    __slots__ = ("cell", "full", "parts", "refs", "qids", "poison", "bad")

    def __init__(self, cell, full):
        self.cell, self.full = cell, bool(full)
        self.parts, self.refs, self.qids = {}, {}, {}
        self.poison, self.bad = None, False


def cell_str(cell):
    """A cell's "z/x/y" (a CellKey, a (z, x, y) tuple or the string)."""
    if isinstance(cell, str):
        return cell
    z, x, y = (int(v) for v in cell)
    return f"{z}/{x}/{y}"


def _stack():
    s = getattr(_tl, "stack", None)
    if s is None:
        s = _tl.stack = []
    return s


def begin(cell, full):
    """Open a context for cell's joins on this thread (innermost)."""
    c = Ctx(cell_str(cell), full)
    _stack().append(c)
    return c


def note(cell, name, value, via, ref=None, qids=None):
    """A join site's read of cell: part name = [value, via] (value None: not to be had)."""
    if not ON:
        return
    cs = cell_str(cell)
    for c in reversed(_stack()):
        if c.cell == cs:
            break
    else:
        return
    got = [value, via]
    had = c.parts.get(name)
    if had is not None and had != got:
        c.poison = c.poison or "renote"
        return
    c.parts[name] = got
    if value is None:
        c.bad = True
    if ref is not None:
        c.refs[name] = ref
    if qids is not None:
        c.qids[name] = list(qids)


def poison(reason, cell=None):
    """Poison this thread's innermost context, with cell: the innermost of that cell (none open: nothing)."""
    if not ON:
        return
    s = _stack()
    if cell is not None:
        cs = cell_str(cell)
        s = [c for c in s if c.cell == cs]
    if s and s[-1].poison is None:
        s[-1].poison = str(reason)


def end(ctx, good):
    """Close ctx (pop it), write its line, return its Wit."""
    s = _stack()
    if ctx in s:
        s.remove(ctx)
    w = Wit(ctx.cell, ctx.full, bool(good) and not ctx.bad, ctx.parts, ctx.refs, ctx.qids, ctx.poison)
    _write({"cell": w.cell, "full": w.full, "role": "decode" if w.full else "lane_context", "good": w.good,
            "parts": w.parts, "qids": w.qids, "poison": w.poison})
    return w


def part_digest(name, part):
    """A rails / lanes part's value in a line: the digest of that one part (decisions' dec_slice_digest of
    [(name, part)]), part a DecSlice (decisions._shard_slice)."""
    import fast
    return fast._ef.dec_slice_digest([(name, part)])


def _write(doc):
    global _file
    if not ON:
        return
    line = json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n"
    with _lock:
        pid = os.getpid()
        if _file is None or _file[0] != pid:        # (a forked worker: its own file)
            d = os.path.join(DIR, "wit")
            os.makedirs(d, exist_ok=True)
            _file = [pid, open(os.path.join(d, f"{pid}.jsonl"), "a", encoding="utf-8"), 0]
        _file[1].write(line)
        _file[1].flush()
        if "end" not in doc:
            _file[2] += 1


def close_file():
    """At a worker's clean exit: the {"end": <lines>} line, the file closed."""
    global _file
    if not ON:
        return
    with _lock:
        n = _file[2] if _file is not None and _file[0] == os.getpid() else 0
    _write({"end": n})
    with _lock:
        if _file is not None:
            _file[1].close()
            _file = None


def _reset():
    """Tests: forget the open file and this thread's stack."""
    global _file
    with _lock:
        if _file is not None:
            try:
                _file[1].close()
            except OSError:
                pass
            _file = None
    _tl.stack = []
