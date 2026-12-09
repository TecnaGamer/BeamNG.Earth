"""tq411 narrow M: a trace-only POSITIVE FINDER for one chain (BNGE_JOBTRACE on; imported by the hooks only then).

The chain: a cell's gradesep spans made with a stand-in neighbour row selected (gradesep._spans: a `_bnge_fallback`
layer's row in the gather) are kept in the shared memo (roads._FACTS_MEM, gradesep._spans_kept) with no fault in the
maker's thread, taken by a second closure of the same cell, go through one full raw fill (roads._raw_memo) and are
published as the cell's facts (roads._cell_ranges -> revisit.store "cellfacts" said True): event `stored_short`.

What a `stored_short` asserts: a stand-in layer's rows were selected into this cell's span making; those spans (made
in this call or taken whole from the shared memo) were used by this fill; the fill's rows, compared one by one by
identity, are the rows handed to range_snapshot; the store said True. Not asserted: that a span changed because of the
stand-in. Anything else is never a claim: the report says "no positive seen; coverage not established".

Hooks never emit: an event is one deque append (oldest dropped past QUEUE's maxlen; the per-process `admit_seq` gap
shows it). pools._call drains at most DRAIN_MAX events through jobtrace.emit once the job lock is released
(jobtrace.drain_admit). State: SIDE (the shared memo's
key -> record; only set inside roads._FACTS_LOCK holds; a soft cap), QUEUE, and per thread a weak note of the last span
making and the active publishing captures (their row list only while the capture runs)."""
import collections
import itertools
import os
import threading
import weakref

import jobtrace

SHORT = "short"                     # a stand-in layer's row was selected into the span making
UNATTRIBUTED = "unattributed"       # raceway digging on: _under_raceways reads every layer, selected or not
STANDIN_NO_ROW = "standin_no_row"   # a stand-in layer was there, no row of it selected
NONE = "none"

SIDE = {}                           # roads._FACTS_MEM gradesep key -> record (touched only in its _FACTS_LOCK holds)
SIDE_CAP = 4096                     # soft: read outside the lock, may pass by the number of racing threads
QUEUE = collections.deque(maxlen=256)
DRAIN_MAX = 256                     # pop attempts per drain, whatever other producers append meanwhile
SEQ = itertools.count()
_tl = threading.local()

try:        # (a forked child drains only its own events; its admit_seq goes on from the parent's: gaps stay gaps)
    os.register_at_fork(after_in_child=QUEUE.clear)
except Exception:
    pass


def _event(name, **f):
    QUEUE.append((next(SEQ), name, f))


def _cell(feats):
    try:
        c = feats.__dict__.get("_bnge_cell")
        return str(c[0]) if c else None
    except Exception:
        return None


def _frames():
    fr = getattr(_tl, "frames", None)
    if fr is None:
        fr = _tl.frames = []
    return fr


def _mark(feats, state):
    """Note state on this thread's active captures of this layer: SHORT sets the flag, anything else the note."""
    for fr in getattr(_tl, "frames", None) or ():
        if fr[0]() is feats:
            if state == SHORT:
                fr[2] = True
            else:
                fr[3] = state


def spans_note(feats, lays, row_layer):
    """#1 (gradesep._spans, the rows selected): this thread's note for this layer (weak)."""
    try:
        fb = {k for k, f in enumerate(lays) if "_bnge_fallback" in f.__dict__}
        import racedig
        if fb and not fb.isdisjoint(row_layer.tolist() if hasattr(row_layer, "tolist") else row_layer):
            state = SHORT
        elif racedig.ON:
            state = UNATTRIBUTED
        elif fb:
            state = STANDIN_NO_ROW
        else:
            state = NONE
        _tl.span = (weakref.ref(feats), state)
    except Exception:
        pass


def enter():
    """#2 (gradesep._spans_kept's start): this thread's span note cleared; the module."""
    _tl.span = None
    import sys
    return sys.modules[__name__]


def reused(feats, rec):
    """#4: a hit of the shared memo with its record (None: no record)."""
    try:
        if rec == SHORT:
            _event("reused_spans", cell=_cell(feats))
        _mark(feats, rec if rec is not None else "no_side")
    except Exception:
        pass


def kept(feats):
    """#5 (inside the shared memo's put hold, after the put): the put's record, this thread's note for this layer, or
    None for none or past the soft cap (the put then removes its key from SIDE). No event, no mark: put_done."""
    try:
        _tl.put = NONE
        sp = getattr(_tl, "span", None)
        _tl.span = None
        state = sp[1] if sp is not None and sp[0]() is feats else NONE
        _tl.put = state
        return None if state == NONE or len(SIDE) >= SIDE_CAP else state
    except Exception:
        return None


def put_done(feats):
    """#6 (after the hold, the put done): event kept_spans when short (queued only once the entry is in the memo,
    outside its lock: Codex impl-r1 P2b); this thread's captures of the layer marked."""
    try:
        state = getattr(_tl, "put", NONE)
        _tl.put = None
        if state == SHORT:
            _event("kept_spans", cell=_cell(feats))
        _mark(feats, state)
    except Exception:
        pass


def offered(feats, rows, full):
    """#7 (roads._raw_memo, every row made by the fill): the rows offered, kept only by an active capture of this
    layer on this thread."""
    try:
        if full:
            for fr in getattr(_tl, "frames", None) or ():
                if fr[0]() is feats:
                    fr[1] = rows
    except Exception:
        pass


def capture(feats, fn):
    """#8/#9 (roads._cell_ranges, the publishing call): (fn(feats), (verdict, cell)). Verdict: "fill" (no full fill in
    this call), "rows" (a row handed back is not the one the fill offered), SHORT, or the note ("no_note" none).
    The frame and its row list are gone when this returns or raises."""
    try:
        fr = [weakref.ref(feats), None, False, None]
        frames = _frames()
        frames.append(fr)
    except Exception:
        return fn(feats), ("error", _cell(feats))
    try:
        rows = fn(feats)
        try:
            off = fr[1]
            if off is None:
                v = "fill"
            elif len(off) != len(rows) or any(a is not b for a, b in zip(rows, off)):
                v = "rows"
            elif fr[2]:
                v = SHORT
            else:
                v = fr[3] or "no_note"
        except Exception:
            v = "error"
        return rows, (v, _cell(feats))
    finally:
        fr[1] = None
        for k in range(len(frames) - 1, -1, -1):
            if frames[k] is fr:
                del frames[k]
                break


def stored(prov, ok):
    """#10: the facts write's outcome; nothing when the store said False."""
    try:
        if not ok:
            return
        v, cell = prov
        if v == SHORT:
            _event("stored_short", cell=cell)
        else:
            _event("stored_other", cell=cell, reason=v)
    except Exception:
        pass


def drain():
    """(jobtrace.drain_admit: pools._call, the job lock released) at most DRAIN_MAX queued events through
    jobtrace.emit, the native bounded enqueue, each with its admit_seq; no flush."""
    try:
        for _ in range(DRAIN_MAX):
            try:
                seq, name, f = QUEUE.popleft()
            except IndexError:
                break
            jobtrace.emit(name, admit_seq=seq, **f)
    except Exception:
        pass


def _held():
    """(tests) the row lists this thread's captures still hold."""
    return [fr[1] for fr in getattr(_tl, "frames", None) or () if fr[1] is not None]
