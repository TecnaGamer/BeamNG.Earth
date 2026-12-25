"""The roads layer as mapdata.MapData._decoded_layer leaves it, kept on disk for the server's other processes and the
next run: a cell's roads with OpenStreetMap's road, rail and lane tags joined, the level ways promoted, the merged highways'
lane sections split out and the bends rounded (roadsmooth.py). Every process made them again for each cell it read
(~20 ms of thread CPU a city cell, the lane sections and the rounding 0.9 of it: 752 decodes, 17 CPU-s of a first visit
to York PA across its processes, 4.7 s of them in the process whose first graded block everything waited for;
2026-11-12), and none of it was shared.

One folder per cell beside the layer's mirrored arrays (<cache>/mapdata-mirror/.../<y>.dec: the arrays in one zstd
frame and an "ok" marker; counted and cut back with the mirror, mapdata.prune_mirror). The marker's first line is the key: this
format, the decoder's code (decoder_id: the modules a decode runs through, DECODER, and the native sources behind them; a
change of any other module keeps what is here) with the build switches (revisit.switches_key), the
layer file's stamp (size and time), the tag data's versions and the modules' switches. Its JSON holds the arrays'
table, the attribute and rule names in the layer's own order, the object columns (the joined tags: None, strings,
numbers, lists, tuples, dicts, numpy scalars and arrays, each given back as its own type), the state kept on the layer
(the tag nodes, the lane sections' joints), and the neighbour
cells the lane sections read with their files' stamps (checked again at each read).

Only a complete layer is kept: nothing it read failed (revisit.thread_faults unchanged), every neighbour cell was read,
and it holds nothing this file cannot give back exactly (an unknown value type, an attribute on the layer this file
does not know: not kept, made again as before). A read gives arrays of its own (copies, writable: as a decode's)."""
import hashlib
import json
import logging
import os
import re
import threading
import time

import numpy as np

import jobtrace
import mapgeom

log = logging.getLogger("earthd.roadlayercache")

ON = os.environ.get("BNE_ROADS_DEC", "on") not in ("off", "0", "false")
FORMAT = 3                  # raise it when a decode gives something else for a reason decoder_id does not see (data beside
#                             the code, a library). (2: the OSM road tags' build in the key, joined at the decode:
#                             mapdata roads 10; 3: decoder_id in place of the whole server's code id)
# The server modules a roads decode runs through (mapdata._decoded_layer's roads branch up to _dec_store, and this file's
# encode / decode): their sources are the layer's code identity. tests/test_roads_decoder.py follows the names used from
# there through the modules' imports and fails on one that is neither here nor in its list of those that change nothing.
DECODER = ("dmath", "dnp", "fast", "geodesy", "lanesections", "levelways", "mapcells", "mapdata", "mapgeom", "oneway_joins",
           "osmtags", "osmtagshards", "polygon", "railtags", "roadlanes", "roadlayercache", "roads", "roadsmooth")
ID_FILE = "ROADS_DECODER_ID"    # a packaged app's (no sources beside it): source_digest, written by tools/build_app.py
# kept on the layer beside its arrays (_lane_section_joints: lanesections' joints as the split made them, before
# the bends were rounded: read from the rounded lines instead, a slip road's mouth stood elsewhere and one building of
# an I-83 tile was cut differently, 2026-11-12)
STATE = ("_lanes_built", "_rails_built", "_osm_built", "_rail_nodes", "_sign_nodes", "_road_revision",
         "_lane_section_joints")
MEMOS = ("_xy_in", "_centres", "_boxes", "_boxes_in", "_ll_boxes", "_lonlat_boxes", "_feature_boxes", "_ecef",
         "_id_pos", "_ids_at")      # pure in the arrays, made again when asked for: not kept
FIELDS = ("layer", "ids", "kind", "part_off", "ring_off", "coord_off", "lonlat", "en", "own", "clipped", "attrs", "rules")
_T = "\x00t"                # the marks in the JSON: a tuple,
_A = "\x00a"                # a numpy array [dtype, shape, its bytes in hex],
_S = "\x00s"                # a numpy scalar [dtype, its bytes in hex],
_D = "\x00d"                # a dict with keys that are not strings [[key, value], ...]
_MARKS = (_T, _A, _S, _D)


class Unkept(Exception):
    """The layer holds something that cannot be given back exactly."""


def _enc(v):
    t = type(v)
    if v is None or t in (str, int, float, bool):
        return v
    if t is list:
        return [_enc(x) for x in v]
    if t is tuple:
        return {_T: [_enc(x) for x in v]}
    if t is dict:
        if any(type(k) is not str or k in _MARKS for k in v):
            return {_D: [[_enc(k), _enc(x)] for k, x in v.items()]}
        return {k: _enc(x) for k, x in v.items()}
    if t is np.ndarray and not v.dtype.hasobject:
        return {_A: [np.lib.format.dtype_to_descr(v.dtype), list(v.shape), np.ascontiguousarray(v).tobytes().hex()]}
    if isinstance(v, np.generic) and not v.dtype.hasobject:
        return {_S: [np.lib.format.dtype_to_descr(v.dtype), v.tobytes().hex()]}
    raise Unkept(t.__name__)


def _array_value(spec, scalar):
    """A marked NumPy value in an object column or retained layer state."""
    if scalar:
        descr, hx = spec
    else:
        descr, shape, hx = spec
    raw = bytes.fromhex(hx)
    a = np.frombuffer(raw, np.lib.format.descr_to_dtype(descr if isinstance(descr, str) else [tuple(x) for x in descr]))
    return a[0] if scalar else a.reshape(shape).copy()


def source_digest(here):
    """The hash of DECODER's sources in folder here (CRLF read as LF), or None when one is not there. fast.py without its
    MIN_VERSION line: that names the newest kernel of the whole server, and the kernels a decode uses are in the native
    module's own digest (decoder_id)."""
    h = hashlib.sha256()
    try:
        for m in DECODER:
            with open(os.path.join(here, m + ".py"), "rb") as fh:
                src = fh.read().replace(b"\r\n", b"\n")
            if m == "fast":
                src = re.sub(rb"(?m)^MIN_VERSION = .*$", b"", src)
            h.update(m.encode() + b"\0" + len(src).to_bytes(8, "little") + src)
    except OSError:
        return None
    return h.hexdigest()


def _decoder_id(here):
    import fast
    native = getattr(fast._ef, "ROADS_DECODE_SRC", None)    # (decodesrc.rs: its sources' digest, made when it was built)
    if not native:
        return None
    src = source_digest(here)
    if src is None:
        try:
            with open(os.path.join(here, ID_FILE), encoding="ascii") as fh:
                src = fh.read().strip()
        except (OSError, ValueError):
            return None
    return f"{src[:32]}-{native}" if len(src) >= 32 else None


_id = []
_id_lock = threading.Lock()


def decoder_id():
    """The identity of the code a decode is made with (DECODER's sources, the native module's ROADS_DECODE_SRC), once a
    process; None when it cannot be told (a native module built before it, a package without ID_FILE): the caller keys
    by the whole server's code then (revisit.code_key)."""
    with _id_lock:
        if not _id:
            _id.append(_decoder_id(os.path.dirname(os.path.abspath(__file__))))
        return _id[0]


def key(code, stamp, rails, lanes, switches, osm):
    """The key of a decode: the code, the layer file's stamp, the rail / lane / OSM road tags' builds it joined, the
    switches."""
    return json.dumps([FORMAT, code, stamp, rails, lanes, switches, osm], sort_keys=True)


def encode(f):
    """(arrays {name: ndarray}, meta dict) of Features f, or raises Unkept."""
    # (not kept, not refused: _bnge_joinev / _bnge_ctx, the decode's join evidence and lane-section context for the
    # decision archive, tq557 D3 S3/S4: a restored layer has none, its archive lookups miss)
    extra = set(f.__dict__) - set(FIELDS) - set(STATE) - set(MEMOS) - {"_bnge_gradesep", "_bnge_neighbours", "_bnge_cell",
                                                                       "_bnge_joinev", "_bnge_ctx"}
    if extra:
        raise Unkept("state " + ",".join(sorted(extra)))
    arrays, objs = {}, {}
    for name in ("ids", "kind", "part_off", "ring_off", "coord_off", "lonlat", "en", "own", "clipped"):
        v = getattr(f, name)
        if v is not None:
            if not isinstance(v, np.ndarray):
                raise Unkept(name)
            arrays["f." + name] = v
    for k, v in f.attrs.items():
        if not isinstance(v, np.ndarray):
            raise Unkept("attr " + k)
        if v.dtype.hasobject:
            if v.ndim != 1:
                raise Unkept("attr " + k)
            # (its values that are not None, at their rows: most joined tag columns are None all the way down, and
            # a value per row was 7 of a big cell's 16 ms to read back)
            vals = v.tolist()
            at = [i for i, x in enumerate(vals) if x is not None]
            objs[k] = {"n": len(vals), "at": at, "v": [_enc(vals[i]) for i in at]}
        else:
            arrays["a." + k] = v
    for k, r in f.rules.items():
        for col in ("feature", "value", "start", "end"):
            v = getattr(r, col)
            if not isinstance(v, np.ndarray) or v.dtype.hasobject:
                raise Unkept(f"rule {k}.{col}")
            arrays[f"r.{k}.{col}"] = v
    state = {}
    for k in STATE:
        if k in f.__dict__:
            state[k] = _enc(f.__dict__[k])
    meta = {"layer": f.layer, "attrs": list(f.attrs), "rules": list(f.rules), "objs": objs, "state": state}
    return arrays, meta


def decode(arrays, meta):
    """The Features of encode's (arrays, meta): arrays of its own."""
    import fast
    fast.require(664, "road_cache_items")

    def own(name):
        a = arrays.get(name)
        return None if a is None else np.array(a)       # (a copy: writable, not the file's mapping)
    f = mapgeom.Features(meta["layer"], own("f.ids"), own("f.kind"), own("f.part_off"), own("f.ring_off"),
                         own("f.coord_off"), own("f.lonlat"), own("f.en"), own("f.own"), own("f.clipped"))
    for k in meta["attrs"]:
        if k in meta["objs"]:
            o = meta["objs"][k]
            col = np.full(int(o["n"]), None, object)
            fast._ef.road_cache_items(col, o["at"], o["v"], _array_value)
            f.attrs[k] = col
        else:
            f.attrs[k] = own("a." + k)
    for k in meta["rules"]:
        f.rules[k] = mapgeom.RuleTable(*(own(f"r.{k}.{col}") for col in ("feature", "value", "start", "end")))
    state = meta["state"]
    fast._ef.road_cache_items(f.__dict__, state.keys(), state.values(), _array_value)
    return f


BLOB = "roads.zst"          # the arrays' bytes one after another, one zstd frame (level 1: a city cell's 2.6 MB of
LEVEL = 1                   # coordinates and fixed-width strings in ~0.4 MB; mapped files would be the layer again on disk)


def _ef():
    import fast
    fast.require(171, "zstd_pack")
    return fast._ef


def _blob(arrays):
    """(table [[name, dtype, shape, offset]], bytes) of arrays."""
    table, parts, off = [], [], 0
    for n, a in arrays.items():
        a = np.ascontiguousarray(a) if a.ndim else a
        table.append([n, np.lib.format.dtype_to_descr(a.dtype), list(a.shape), off])
        parts.append(a.tobytes())
        off += a.nbytes
    return table, b"".join(parts)


def _unblob(table, raw):
    out = {}
    for n, descr, shape, off in table:
        dt = np.lib.format.descr_to_dtype(descr if isinstance(descr, str) else [tuple(x) for x in descr])
        count = int(np.prod(shape)) if shape else 1
        if off + count * dt.itemsize > len(raw):
            raise ValueError(f"{n} past the end")
        out[n] = np.frombuffer(raw, dt, count, off).reshape(shape)
    return out


def load(d, want, stamp_of):
    """The Features kept in folder d under key want, or None. stamp_of(cell string) -> the stamp now of a neighbour
    cell's layer file (None: not there)."""
    t0 = time.perf_counter() if jobtrace.ON else None
    try:
        with open(os.path.join(d, "ok"), encoding="utf-8") as fh:
            got, head = fh.readline().rstrip("\n"), fh.read()
        if got != want:
            return None
        head = json.loads(head)
        for cell, stamp in head["meta"]["ctx"]:
            if stamp_of(cell) != stamp:
                return None
        with open(os.path.join(d, BLOB), "rb") as fh:
            raw = _ef().zstd_unpack(fh.read(), int(head["size"]))
        if len(raw) != int(head["size"]):
            return None
        f = decode(_unblob(head["arrays"], raw), head["meta"])
        os.utime(os.path.join(d, "ok"))             # (read: the last to go, as the mirror's)
        if t0 is not None:
            jobtrace.ms_rlc(time.perf_counter() - t0, head["size"])
        return f
    except FileNotFoundError:
        return None
    except Exception as e:          # (damaged, or of another build's shape: made again)
        log.debug("road layer %s: not read: %s: %s", d, type(e).__name__, e)
        return None


def has(d, want):
    """Is a layer kept in folder d under key want (its marker's first line, and its BLOB there: an eviction cut short
    leaves the marker without it, and a marker alone kept the layer from being written again: Codex r2 P2 on our take
    of #1660)?"""
    try:
        with open(os.path.join(d, "ok"), encoding="utf-8") as fh:
            if fh.readline().rstrip("\n") != want:
                return False
        return os.path.isfile(os.path.join(d, BLOB))
    except OSError:
        return False


def store(d, want, f, ctx):
    """Features f written to folder d under key want (ctx: [(neighbour cell string, its file's stamp)]): the bytes
    written, or 0 when it is not kept."""
    got = _prepare(d, want, f, ctx)
    return _write(*got) if got is not None else 0


def _prepare(d, want, f, ctx):
    """store's part that reads f (its arrays' bytes copied, its table and meta): (d, want, table, raw, meta) or None
    when it is not kept."""
    try:
        arrays, meta = encode(f)
    except Unkept as e:
        log.debug("road layer %s: not kept: %s", d, e)
        return None
    meta["ctx"] = [[c, s] for c, s in ctx]
    try:
        table, raw = _blob(arrays)
    except Exception as e:
        log.debug("road layer %s: not written: %s: %s", d, type(e).__name__, e)
        return None
    return d, want, table, raw, meta


def _write(d, want, table, raw, meta):
    """store's part that writes (the frame packed, the folder renamed into place): the bytes written, or 0."""
    try:
        z = bytes(_ef().zstd_pack(raw, LEVEL))
        # (another key's, or another process's of the same: moved aside whole by the publish, never deleted here;
        # only the root process's pruner deletes in the mirror, mapdata._MirrorTmp)
        import mapdata
        with mapdata._MirrorTmp(d) as t:
            with t.open(BLOB) as fh:
                fh.write(z)
            with t.open("ok", text=True) as fh:
                fh.write(want + "\n" + json.dumps({"arrays": table, "size": len(raw), "meta": meta}))
            return len(z) if t.publish() else 0
    except Exception as e:
        log.debug("road layer %s: not written: %s: %s", d, type(e).__name__, e)
        return 0


# The writes on a thread of their own (2026-11-21, road waits): a cell's decode handed its layer to the tiles waiting for
# it only once the layer was packed and written, and on a first visit's busy disk that was most of the wait of a road
# tile's neighbour reads (26 of a Newark tile's 65 s in the writes). What the write reads of the layer is copied before
# the decode returns (_prepare); the pack, the files and the rename follow. A write not done when the process ends is
# lost: the layer is decoded again next time, as before. BNE_ROADS_DEC_ASYNC=off: written before the decode returns.
ASYNC = os.environ.get("BNE_ROADS_DEC_ASYNC", "on") not in ("off", "0", "false")
PENDING_MAX = 16            # writes queued at most (~2.6 MB a city cell's; past it the decode writes its own)
_queue = []
_cv = threading.Condition()
_busy = [0]
_thread = []


def store_later(d, want, f, ctx, on_written=None):
    """store, its write on the writer thread (ASYNC; on_written(bytes) after it). The bytes written when written here
    (not ASYNC, or the queue full), else 0."""
    got = _prepare(d, want, f, ctx)
    if got is None:
        return 0
    with _cv:
        if ASYNC and len(_queue) < PENDING_MAX:
            _queue.append((got, on_written))
            if not _thread or not _thread[0].is_alive():
                t = threading.Thread(target=_writer, daemon=True, name="roads-dec-write")
                _thread[:] = [t]
                t.start()
            _cv.notify()
            return 0
    size = _write(*got)
    if size and on_written is not None:
        on_written(size)
    return size


def _writer():
    while True:
        with _cv:
            while not _queue:
                _cv.wait()
            got, on_written = _queue.pop(0)
            _busy[0] += 1
        try:
            size = _write(*got)
            if size and on_written is not None:
                on_written(size)
        except Exception as e:      # (never the writer's end)
            log.debug("road layer write: %s: %s", type(e).__name__, e)
        finally:
            with _cv:
                _busy[0] -= 1
                _cv.notify_all()


def flush(timeout=None):
    """Wait for the queued writes (tests, a clean exit); True when none is left."""
    import time
    end = None if timeout is None else time.monotonic() + timeout
    with _cv:
        while _queue or _busy[0]:
            left = None if end is None else end - time.monotonic()
            if left is not None and left <= 0:
                return False
            _cv.wait(left)
    return True


def pending(d, want):
    """Is a write of folder d under key want queued or being written in this process?"""
    with _cv:
        return any(g[0] == d and g[1] == want for g, _cb in _queue)
