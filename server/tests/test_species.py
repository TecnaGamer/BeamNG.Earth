"""The vegetation species kernels (native/earthfast/src/species.rs: earthfast.species_groups, conifer_share,
conifer_odds, veteran_oaks, open_groups, coast_palms), called directly with hashed inputs (PR #1545, slice B: the
kernels land before vegetation.py's wrappers, which read the maps and come with slice D, whose own tests read the maps
for real). The inputs come from integer hashes (not numpy's generators, whose streams may change between versions) and
cover every Koppen class, biome and realm, the rules' ecoregion sets, NaN map shares, heights above the sea and without,
and batches both under and over 64 trees. The digests are of the kernels' outputs: a changed digest is a changed rule
(bump vegetation.VERSION with it once the wrappers exist). Record them with BNGE_UPDATE_GOLDEN=1 on the release binaries
of BOTH platforms (the same bits on Linux and Windows: GitHub #1169); a binary of 702 or newer without the kernels fails
here, only an older one skips.

The validated-input layer (native/earthfast/src/pyin.rs, Codex slice B r2): every entry point validates ALL its inputs
(exact numpy.ndarray / list / tuple / int / bool, dtype, rank, lengths against the batch and SPECIES_MAX_BATCH,
strides, alignment) before it copies any, and copies them before any Python runs. InputLayerTest drives that contract
through every array argument of every entry point; SpeciesAbortTest runs the cases that aborted the process (failed
infallible allocations of 2**40-item broadcast arrays, callbacks changing inputs) one per subprocess on a DEBUG cdylib.

BNGE_EARTHFAST_DEBUG=/path/to/libearthfast.so (a debug build: debug assertions and overflow checks on; the build
command is in the slice's impl note): this module (and every subprocess it starts) loads a copy of that library from a
temp dir put first on sys.path, so server/earthfast.abi3.so is never overwritten. SpeciesAbortTest skips without it."""
import atexit
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import numpy as np

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
DEBUG_LIB = os.environ.get("BNGE_EARTHFAST_DEBUG") or None
_LIB_DIRS = {}


def _lib_dir(lib):
    """A temp dir holding lib as this platform's module file (one copy per process; removed at exit)."""
    if lib not in _LIB_DIRS:
        d = tempfile.mkdtemp(prefix="bnge-earthfast-")
        shutil.copy2(lib, os.path.join(d, "earthfast.pyd" if os.name == "nt" else "earthfast.abi3.so"))
        atexit.register(shutil.rmtree, d, True)
        _LIB_DIRS[lib] = d
    return _LIB_DIRS[lib]


if DEBUG_LIB and "earthfast" not in sys.modules:
    sys.path.insert(0, _lib_dir(DEBUG_LIB))
import fast  # noqa: E402

SPECIES_VERSION = 702       # (lib.rs VERSION with species.rs; fast.SPECIES_ABI names the interface)
KERNELS = ("species_groups", "conifer_share", "conifer_odds", "veteran_oaks", "open_groups", "coast_palms")
UPDATE = os.environ.get("BNGE_UPDATE_GOLDEN") == "1"
MAX_BATCH = 1 << 21         # (pyin.rs MAX_BATCH = earthfast.SPECIES_MAX_BATCH: tq1545-b-maxbatch.md)
SRC = SERVER.parent / "native" / "earthfast" / "src"

# (lat0, lat1, lon0, lon1, step in degrees): the world, then the regions the rules are for
BOXES = ((-58, 72, -180, 180, 2.0), (35, 70, -10, 40, 0.5), (30, 45, 128, 146, 0.5), (25, 50, -125, -70, 0.5),
         (36, 44, -10, 4, 0.2), (-23, 23, -180, 180, 3.0), (-45, -20, 110, 155, 1.5), (-55, -30, -75, -55, 1.5))
GROUPS_IN = (0, 0, 0, 1, 1, 1, 2, 4, 5, 6, 7, 9, 10, 11, 26, 27, 28, 29, 30)
LAND_COVER = (10, 10, 10, 20, 30, 40, 50, 60, 80, 90, 95, 100)
# the eco_sets handed over (north conifer, Japan, Great Lakes, eucalypt plantations) and the IDs the rules name
ECO_SETS = [[701, 702, 703], [711, 712], [721, 722], [731, 732, 648]]
ECO_IDS = (0, 0, 0, 1, 89, 233, 596, 643, 648, 652, 785, 792, 800, 804, 834, 701, 702, 711, 721, 731, 732, 999)

# Recorded on Linux x86-64 from a local 702 build (BNGE_UPDATE_GOLDEN=1); Windows and the 702 release binaries to be
# confirmed by the runner (A) before release (both must print this dict byte for byte). Every digest equals the one
# recorded on the pre-slice-B kernels (a debug cdylib of e981b9492, before the validated-input layer): no output changed.
GOLDEN = {
    'coast_palms': '|u1[92244]:86d649a6af004d23ee965ff4',
    'conifer_odds': '<f8[92244]:e9018a5e0df93ee5c33dfba0',
    'conifer_odds is_tree': '<f8[92244]:7112e142d8ffdbdbc1995575',
    'conifer_odds no trees': '<f8[92244]:236bb6b88de777dd78f58dbb',
    'conifer_share': '<f8[92244]:f207d16c33325ba89740e1f1',
    'conifer_share north=False': '<f8[92244]:7d6c8420d0353dcb0403dc85',
    'open_groups': '|u1[92244]:56ec285cdd4a7b0fd32efa9b',
    'species_groups elev=False stand=True alt=False': '|u1[92244]:d5bf63ee795050f00900e101',
    'species_groups elev=True stand=False alt=True': '|u1[92244]:bcf9ab1a6186022b44063f5f',
    'species_groups elev=True stand=True alt=True': '|u1[92244]:f2f77173ad146bff8c5b36b8',
    'species_groups subset 1': '|u1[1]:77adfc95029e73b173f60e55',
    'species_groups subset 300': '|u1[300]:43307226d6bafb4afe942fe9',
    'species_groups subset 63': '|u1[63]:906c41641632d6d2a61ece13',
    'species_groups subset 64': '|u1[64]:a669334ef6a92a6c5efdcbf3',
    'species_groups subset 65': '|u1[65]:77ac7cab2aa2aaf2f421e1f3',
    'species_groups subset 7': '|u1[7]:a50d6f1eb14c2a00c0ec025d',
    'veteran_oaks': '|u1[92244]:30e9181a2b30a77bcbff7956',
}


def _u(seed, n):
    """n hashed floats in [0, 1) (splitmix64 of the index and the seed): the same on every machine and numpy."""
    with np.errstate(over="ignore"):
        z = np.arange(n, dtype=np.uint64) + np.uint64(seed) * np.uint64(0x9E3779B97F4A7C15)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        z = z ^ (z >> np.uint64(31))
    return (z >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def _pick(seed, n, values):
    v = np.asarray(values)
    return v[np.minimum((_u(seed, n) * len(v)).astype(np.int64), len(v) - 1)]


def _points():
    la, lo = [], []
    for a0, a1, o0, o1, st in BOXES:
        A, B = np.meshgrid(np.arange(a0, a1, st, dtype=np.float64), np.arange(o0, o1, st, dtype=np.float64),
                           indexing="ij")
        la.append(A.ravel())
        lo.append(B.ravel())
    return np.concatenate(la), np.concatenate(lo)


def _sea(lat, lon, deg):
    """The sea callback: a pure function of the point that differs inside one 0.0025 degree cell (so a read off the
    grid shows) and with deg."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    on_grid = np.abs(lat / 0.0025 - np.round(lat / 0.0025)) < 1e-6
    coarse = (np.floor(lat * 1e2) + np.floor(lon * 1e2) + np.floor(deg * 10)) % 3 == 0
    return (on_grid ^ coarse).astype(bool)


def _inputs(seed, per_point=3, elev_on=True, stand_on=True, alt_on=True):
    la, lo = _points()
    lat, lon = np.repeat(la, per_point), np.repeat(lo, per_point)
    # (off the grid points: a read on the MAP_Q grid differs from one at the point)
    lat = lat + 0.0011 * _u(seed * 100 + 90, lat.size)
    lon = lon + 0.0013 * _u(seed * 100 + 91, lon.size)
    return _args(seed, lat, lon, elev_on, stand_on, alt_on)


def _args(seed, lat, lon, elev_on=True, stand_on=True, alt_on=True):
    n = lat.size
    s = seed * 100
    f64 = np.float64
    group = _pick(s + 1, n, GROUPS_IN).astype(np.uint8)
    height = (1.0 + 34.0 * _u(s + 2, n)).astype(np.float32).astype(f64)
    lcls = _pick(s + 3, n, LAND_COVER).astype(np.uint8)
    koppen = _pick(s + 4, n, range(0, 31)).astype(np.int64)
    elev = (-5.0 + 2605.0 * _u(s + 5, n)) if elev_on else np.zeros(n)
    h = [_u(s + 10 + k, n) for k in range(6)]
    eco_raw = _pick(s + 20, n, ECO_IDS).astype(np.int64)
    eco = np.where(_u(s + 21, n) < 0.1, 785, eco_raw).astype(np.int64)     # (eco_med's fringe)
    bio = _pick(s + 22, n, range(1, 15)).astype(np.int64)
    realm = _pick(s + 23, n, range(1, 9)).astype(np.int64)
    cg = np.where(_u(s + 24, n) < 0.2, np.nan, _u(s + 25, n))
    tg = np.stack([_u(s + 30 + k, n) * 0.3 for k in range(7)], axis=1)
    tg[_u(s + 26, n) < 0.3] = np.nan                                       # (the genus map has no say)
    evb = _u(s + 27, n) * 0.5
    return dict(group=group, height=height, lat=np.ascontiguousarray(lat, f64), lon=np.ascontiguousarray(lon, f64),
                lcls=lcls, koppen=koppen, elev=np.ascontiguousarray(elev, f64), has_elev=bool(elev_on),
                u_broad=h[0], u_conifer=h[1], u_snag=h[2], u_palm=h[3], u_alt=h[4] if alt_on else h[2],
                u_stand=h[5] if stand_on else None, eco_raw=eco_raw, eco=eco, bio=bio, realm=realm,
                conifer_grid=cg, treegenus=np.ascontiguousarray(tg, f64), evergreen=evb, eco_sets=ECO_SETS, sea=_sea)


def _digest(a):
    a = np.ascontiguousarray(a)
    return f"{a.dtype.str}{list(a.shape)}:" + hashlib.sha256(a.tobytes()).hexdigest()[:24]


# ---- the validated-input layer's fixtures (InputLayerTest, SpeciesAbortTest) ------------------------------------------

# every array argument of every entry point (the first sets the batch's length)
ARRAYS = {
    "species_groups": ("group", "height", "lat", "lon", "lcls", "koppen", "elev", "u_broad", "u_conifer", "u_snag",
                       "u_palm", "u_alt", "u_stand", "eco_raw", "eco", "bio", "realm", "conifer_grid", "treegenus",
                       "evergreen"),
    "conifer_share": ("m", "lat", "lon", "eco_raw"),
    "conifer_odds": ("share", "height", "is_tree"),
    "veteran_oaks": ("group", "height", "lat", "lcls", "cover", "u"),
    "open_groups": ("group", "open_"),
    "coast_palms": ("group", "lat", "lon", "lcls", "coast", "u"),
}


def _kop(la, lo):
    """A koppen callback: a pure function of the number of points."""
    return np.ascontiguousarray(_pick(9, len(la), range(0, 31)), np.int64)


def _entry_points(n=60, seed=12):
    """Valid keyword arguments of n trees for every entry point; fresh arrays (a test may change them)."""
    lat = 25.0 + 45.0 * _u(seed * 100 + 95, n)
    lon = -10.0 + 140.0 * _u(seed * 100 + 96, n)
    a = _args(seed, lat, lon)
    a["eco_sets"] = [list(s) for s in ECO_SETS]
    c = lambda k: a[k].copy()   # noqa: E731
    g27 = np.where(a["u_broad"] < 0.5, 27, 0).astype(np.uint8)
    g10 = np.where(a["u_alt"] < 0.5, 0, 10).astype(np.uint8)
    return {
        "species_groups": {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in a.items()},
        "conifer_share": dict(m=c("conifer_grid"), lat=c("lat"), lon=c("lon"), eco_raw=c("eco_raw"),
                              north_ids=list(ECO_SETS[0])),
        "conifer_odds": dict(share=c("evergreen"), height=c("height"), is_tree=a["u_broad"] < 0.8),
        "veteran_oaks": dict(group=g27.copy(), height=c("height"), lat=c("lat"), lcls=c("lcls"), cover=c("u_conifer"),
                             u=c("u_snag")),
        "open_groups": dict(group=g27.copy(), open_=a["u_palm"] < 0.3),
        "coast_palms": dict(group=g10, lat=c("lat"), lon=c("lon"), lcls=c("lcls"), coast=a["u_snag"] < 0.2,
                            u=c("u_palm"), koppen=_kop),
    }


def _call(name, kw):
    return getattr(fast._ef, name)(**kw)


def _sea_fixture(n=4):
    """species_groups arguments whose trees reach the sea callback (the F3 town palms: Csa, built, broadleaf)."""
    a = _args(7, np.full(n, 36.4141), np.full(n, 4.6262), elev_on=False)
    a.update(group=np.zeros(n, np.uint8), lcls=np.full(n, 50, np.uint8), koppen=np.full(n, 8, np.int64),
             u_palm=np.full(n, 0.12), eco_raw=np.zeros(n, np.int64), eco=np.zeros(n, np.int64),
             bio=np.full(n, 4, np.int64), realm=np.full(n, 5, np.int64), eco_sets=[list(s) for s in ECO_SETS])
    return a


def _coast_fixture(n=8):
    """coast_palms arguments whose every tree is a candidate (the koppen callback runs; koppen 1: all palms)."""
    return dict(group=np.zeros(n, np.uint8), lat=np.full(n, 5.0), lon=np.full(n, 10.0), lcls=np.full(n, 10, np.uint8),
                coast=np.ones(n, bool), u=np.zeros(n), koppen=lambda a, b: np.ones(len(a), np.int64))


class _Sub(np.ndarray):
    """An ndarray subclass (refused: the layer takes exact numpy.ndarray only)."""


def _packed(x):
    """x's values as a packed structured field: byte stride itemsize + 1 (9 for 8-byte items)."""
    s = np.zeros(x.shape, [("x", x.dtype), ("pad", "u1")])
    s["x"] = x
    return s["x"]


def _field16(x):
    """x's values as an aligned structured field (8-byte items at a 16-byte stride; 1-byte items at 9)."""
    s = np.zeros(x.shape, [("x", x.dtype), ("pad", "<f8")])
    s["x"] = x
    return s["x"]


def _unaligned(x):
    """x's values at an odd address (np.frombuffer at offset 1 of a bytearray)."""
    raw = bytearray(x.nbytes + 1)
    v = np.frombuffer(raw, x.dtype, count=x.size, offset=1).reshape(x.shape)
    v[...] = x
    return v


def _rev(x):
    return x[::-1].copy()[::-1]          # (x's values, a negative stride)


def _step3(x):
    return np.repeat(x, 3, axis=0)[::3]   # (x's values, 3 items a step)


# (variant, what it does to a valid array, the class it must raise; "same": must read as the valid array)
BAD = (
    ("longer", lambda x: np.concatenate([x, x[:1]]), ValueError),
    ("one more axis", lambda x: x.reshape(x.shape + (1,)), ValueError),
    ("float32", lambda x: x.astype(np.float32), TypeError),
    ("int32", lambda x: x.astype(np.int32), TypeError),
    ("object", lambda x: x.astype(object), TypeError),
    (">f8", lambda x: x.astype(">f8"), TypeError),
    ("list", lambda x: x.tolist(), TypeError),
    ("subclass", lambda x: x.view(_Sub), TypeError),
    ("packed field", _packed, ValueError),
    ("unaligned", _unaligned, ValueError),
)


def _huge(x, n=1 << 40):
    """x's first item broadcast to n logical items (zero stride: O(1) memory until someone copies it)."""
    return np.broadcast_to(x[:1], (n,) + x.shape[1:])


def _abort_cases():
    """SpeciesAbortTest's cases: name -> (thunk, the class it must raise or "ok"). Each runs alone in a subprocess (a
    process abort shows there as a nonzero exit). Built lazily: no kernel runs until a thunk is called."""
    cases = {}
    # (a) every array argument of every entry point as a 2**40-item broadcast, the others valid
    for name, args in ARRAYS.items():
        for arg in args:
            def thunk(name=name, arg=arg):
                kw = _entry_points()[name]
                kw[arg] = _huge(kw[arg])
                return _call(name, kw)
            cases[f"a {name} {arg} 2**40"] = (thunk, "ValueError")
    # (b) the genus matrix's huge shapes
    for shape in ((60, 1 << 40), (1 << 31, 1 << 31)):
        def thunk(shape=shape):
            kw = _entry_points()["species_groups"]
            kw["treegenus"] = np.broadcast_to(np.float64(np.nan), shape)
            return _call("species_groups", kw)
        cases[f"b treegenus {shape}"] = (thunk, "ValueError")

    # (c) the callbacks' replies as 2**40-item broadcasts
    def sea_huge():
        return fast._ef.species_groups(**dict(_sea_fixture(), sea=lambda la, lo, d: _huge(np.ones(1, bool))))

    def koppen_huge():
        return fast._ef.coast_palms(**dict(_coast_fixture(), koppen=lambda a, b: _huge(np.ones(1, np.int64))))
    cases["c sea reply 2**40"] = (sea_huge, "ValueError")
    cases["c koppen reply 2**40"] = (koppen_huge, "ValueError")

    # (d) r1's: a callback retypes, resizes (refcheck=False: the old buffer freed) or reverses an input in place: the
    # result is the unchanged inputs' (the kernel never reads a caller's array after its snapshot)
    def mutating(kernel, how):
        def thunk():
            if kernel == "coast_palms":
                want = fast._ef.coast_palms(**_coast_fixture())
                kw = _coast_fixture()
                keys = ("u", "lat", "group")
            else:
                want = fast._ef.species_groups(**_sea_fixture())
                kw = _sea_fixture()
                keys = ("lat", "u_palm", "group", "koppen", "treegenus")
            calls = []
            inner = kw["koppen"] if kernel == "coast_palms" else kw["sea"]

            def cb(*a):
                calls.append(1)
                for k in keys:
                    if how == "retype":
                        kw[k].dtype = np.uint8
                    elif how == "resize":
                        kw[k].resize(1, refcheck=False)
                    else:
                        kw[k][...] = kw[k][::-1].copy()
                return inner(*a)
            kw["koppen" if kernel == "coast_palms" else "sea"] = cb
            got = _call(kernel, kw)
            if not calls:
                raise AssertionError("the callback never ran")
            if not np.array_equal(got, want):
                raise AssertionError(f"{got.tolist()} != {want.tolist()}")
            return got
        return thunk
    for kernel in ("coast_palms", "species_groups"):
        for how in ("retype", "resize", "reverse"):
            cases[f"d {kernel} callback {how}s an input"] = (mutating(kernel, how), "ok")

    # (e) (Linux, run with an address-space limit 64 MiB over the process's) every array a consistent broadcast of
    # SPECIES_MAX_BATCH items: valid, but its copies do not fit: MemoryError (an infallible allocation aborts)
    def at_cap():
        n = getattr(fast._ef, "SPECIES_MAX_BATCH", MAX_BATCH)
        kw = _entry_points()["species_groups"]
        for k in ARRAYS["species_groups"]:
            kw[k] = _huge(kw[k], n)
        return _call("species_groups", kw)
    cases["e species_groups at the cap, 64 MiB"] = (at_cap, "MemoryError")

    # (f) callbacks that raise, return their own argument, re-enter the kernel, or collect garbage and drop references
    class Boom(Exception):
        pass

    def raising(exc):
        def thunk():
            def sea(la, lo, d):
                raise exc("from the callback")
            return fast._ef.species_groups(**dict(_sea_fixture(), sea=sea))
        return thunk
    cases["f sea raises"] = (raising(Boom), "Boom")
    cases["f sea raises KeyboardInterrupt"] = (raising(KeyboardInterrupt), "KeyboardInterrupt")
    cases["f koppen raises"] = (lambda: fast._ef.coast_palms(**dict(_coast_fixture(), koppen=lambda a, b: 1 // 0)),
                                "ZeroDivisionError")
    cases["f sea returns its argument"] = (
        lambda: fast._ef.species_groups(**dict(_sea_fixture(), sea=lambda la, lo, d: la)), "TypeError")
    cases["f koppen returns its argument"] = (
        lambda: fast._ef.coast_palms(**dict(_coast_fixture(), koppen=lambda a, b: a)), "TypeError")

    def reentry(kernel):
        def thunk():
            fix = _coast_fixture if kernel == "coast_palms" else _sea_fixture
            want = _call(kernel, fix())
            kw = fix()
            key = "koppen" if kernel == "coast_palms" else "sea"
            inner, calls = kw[key], []

            def cb(*a):
                calls.append(_call(kernel, fix()).tolist())    # (the same kernel, re-entered)
                return inner(*a)
            kw[key] = cb
            got = _call(kernel, kw)
            if not calls or calls[0] != want.tolist() or not np.array_equal(got, want):
                raise AssertionError(f"re-entry: {calls} {got.tolist()} {want.tolist()}")
            return got
        return thunk
    cases["f sea re-enters species_groups"] = (reentry("species_groups"), "ok")
    cases["f koppen re-enters coast_palms"] = (reentry("coast_palms"), "ok")

    def collecting():
        import gc
        want = fast._ef.species_groups(**_sea_fixture())
        kw = _sea_fixture()
        inner = kw["sea"]

        def sea(la, lo, d):
            for k in ("lat", "lon", "u_palm", "treegenus"):
                kw.pop(k, None)               # (the caller's references; the call's own keyword dict keeps its)
            gc.collect()
            return inner(la, lo, d)
        kw["sea"] = sea
        got = fast._ef.species_groups(**kw)
        if not np.array_equal(got, want):
            raise AssertionError(f"{got.tolist()} != {want.tolist()}")
        return got
    cases["f sea collects garbage and drops inputs"] = (collecting, "ok")
    return cases


def _run_abort_case(name):
    """In the subprocess: run one case, print its outcome (`RESULT <name> ok <digest>` or `... refused <class>`)."""
    thunk, _ = _abort_cases()[name]
    try:
        out = thunk()
        print("RESULT", name, "ok", _digest(np.asarray(out)), flush=True)
    except BaseException as e:   # noqa: B902 (the class is the outcome)
        print("RESULT", name, "refused", type(e).__name__, flush=True)
        print(f"{type(e).__name__}: {e}"[:500], file=sys.stderr, flush=True)


LAZY_SKIP = 20_000_000      # (items itertools.islice skips in C before the call: B's GIL request is pending by then)


def _run_lazy_window_case(name, mode):
    """In a FRESH subprocess (no kernel called yet): the slice B soundness review's F1 witness (Fable,
    tq1545b-fable-final.md). rust-numpy fills two lazy cells on first use, PY_ARRAY_API (cast_exact: imports numpy)
    and API_VERSION (is_numpy_2, reached through the descriptor's itemsize / names / subarray), each through PyO3's
    PyOnceLock slow path, which releases the GIL. A call with a non-array first argument fills PY_ARRAY_API only; the
    next call's first argument then had the GIL released between its type number / kind and its shape / strides /
    data. Thread B waits for the GIL while the main thread stays in C (islice, then the kernel called from starmap
    through a partial: no bytecode, so B's drop request stays pending until something releases the GIL), and retypes
    the first argument in place: float64[8] -> complex128[4] (uint8[8] -> uint16[4]); "oob": float64[2] -> a 1-byte
    uint8 array with stride 8. Its other arguments hold 4 items (1 for oob), so the array as passed is refused
    (ValueError: the lengths differ) and, had B run before the first read, the retyped one too (TypeError); "ok" means
    one array was validated half before and half after B ran (oob: 7 bytes read past its buffer). control: one valid
    call first (both cells filled), so B runs only after the call. Prints `RESULT <name> <mode> ok|refused <class>`
    and B's `MUTATED <dtype>`."""
    import functools
    import itertools
    import threading
    n = 4
    kw = _entry_points(n=n)[name]
    first = ARRAYS[name][0]
    valid = kw.pop(first)
    if mode == "oob":
        assert valid.dtype == np.float64, name
        X = np.array([0.5, 0.25])
        kw = {k: (v[:1].copy() if isinstance(v, np.ndarray) else v) for k, v in kw.items()}

        def mutate():
            X.dtype = np.uint8
            X.resize(1, refcheck=False)
            X.strides = (8,)
    elif valid.dtype == np.float64:
        X = np.arange(2 * n, dtype=np.float64) / 10.0

        def mutate():
            X.dtype = np.complex128
    else:
        assert valid.dtype == np.uint8, (name, valid.dtype)
        X = np.zeros(2 * n, np.uint8)

        def mutate():
            X.dtype = np.uint16
    f = functools.partial(getattr(fast._ef, name), **kw)
    try:
        f("not an array")                      # fills PY_ARRAY_API (cast_exact) and nothing of an array is read
    except TypeError:
        pass
    if mode == "control":
        f(valid)                               # a whole valid call: API_VERSION filled too
    ev, log = threading.Event(), []

    def b():
        ev.wait()
        mutate()
        log.append(str(X.dtype))
    t = threading.Thread(target=b)
    t.start()
    it = itertools.starmap(f, itertools.islice(itertools.repeat((X,)), LAZY_SKIP, LAZY_SKIP + 1))
    ev.set()
    try:
        next(it)
        print("RESULT", name, mode, "ok", flush=True)
    except BaseException as e:   # noqa: B902 (the class is the outcome)
        print("RESULT", name, mode, "refused", type(e).__name__, flush=True)
        print(f"{type(e).__name__}: {e}"[:500], file=sys.stderr, flush=True)
    t.join()
    print("MUTATED", *log, flush=True)


def _rust_code(path):
    """A Rust file's code before its #[cfg(test)] module, comments stripped (the lint reads code, not prose)."""
    t = path.read_text(encoding="utf-8").split("#[cfg(test)]", 1)[0]
    return "\n".join(line.split("//", 1)[0] for line in t.splitlines())


class _Kernels(unittest.TestCase):
    """Skips on an earthfast older than species.rs."""

    @classmethod
    def setUpClass(cls):
        ef = fast._ef
        if ef is None or getattr(ef, "VERSION", 0) < SPECIES_VERSION:
            raise unittest.SkipTest(f"earthfast {getattr(ef, 'VERSION', None)} predates species.rs "
                                    f"({SPECIES_VERSION}): {fast.REBUILD}")

    def _isolated(self, body, lib=None, rlimit_mb=None, check=True):
        """Run body in a Python of its own: a kernel that aborts the process (a panic inside numpy's extern "C" borrow
        release, a failed allocation) shows here as a nonzero exit, not as the end of this test run. The child loads
        lib (a copy in a temp dir, first on sys.path) or else the module this process loaded. rlimit_mb (Linux): the
        child's address space is limited to its size after the imports plus that much. Returns the CompletedProcess
        (stdout checked: a nonzero exit fails when check)."""
        here = Path(__file__).resolve().parent
        libdir = _lib_dir(lib) if lib else str(Path(fast._ef.__file__).resolve().parent)
        code = ("import sys, os, warnings\n"
                f"sys.path[:0] = [{libdir!r}, {str(here.parent)!r}, {str(here)!r}]\n"
                "warnings.simplefilter('ignore')\n"
                "import numpy as np\nimport fast\nimport test_species as T\nef = fast._ef\n"
                f"assert ef is not None and os.path.samefile(os.path.dirname(ef.__file__), {libdir!r}), "
                "('another earthfast loaded', getattr(ef, '__file__', None))\n")
        if rlimit_mb:
            code += ("import resource\n"
                     "_vm = [int(l.split()[1]) * 1024 for l in open('/proc/self/status') if l.startswith('VmSize:')][0]\n"
                     f"resource.setrlimit(resource.RLIMIT_AS, (_vm + {int(rlimit_mb)} * 2**20, "
                     "resource.getrlimit(resource.RLIMIT_AS)[1]))\n")
        code += textwrap.dedent(body)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                           cwd=str(here.parent))
        if check:
            self.assertEqual(r.returncode, 0, f"the kernel's process ended with {r.returncode}: {r.stderr[-3000:]}")
        return r


class SpeciesTest(_Kernels):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.seen = {}

    @classmethod
    def tearDownClass(cls):
        if UPDATE:
            print("\nGOLDEN = {")
            for k in sorted(cls.seen):
                print(f"    {k!r}: {cls.seen[k]!r},")
            print("}")

    def check(self, name, out):
        d = _digest(out)
        self.seen[name] = d
        if not UPDATE:
            self.assertIn(name, GOLDEN, "not recorded: BNGE_UPDATE_GOLDEN=1 on the 702 release binaries")
            self.assertEqual(d, GOLDEN[name], f"{name}: another output (a changed rule: see the module's notes)")

    def test_a_702_binary_has_the_kernels(self):
        # (F2: 702 or newer without them is a failure, never a skip)
        self.assertEqual(getattr(fast._ef, "SPECIES_ABI", None), fast.SPECIES_ABI)
        for name in KERNELS:
            self.assertTrue(callable(getattr(fast._ef, name, None)), name)

    def test_species_groups_world_grid(self):
        for elev_on, stand_on, alt_on in ((True, True, True), (False, True, False), (True, False, True)):
            out = fast._ef.species_groups(**_inputs(1, 3, elev_on, stand_on, alt_on))
            self.assertEqual(out.dtype, np.uint8)
            self.assertGreater(len(np.unique(out)), 20, "the grid reaches many of the species")
            self.check(f"species_groups elev={elev_on} stand={stand_on} alt={alt_on}", out)

    def test_species_groups_batch_sizes(self):
        full = _inputs(2, per_point=1)
        n_all = full["lat"].size
        for n in (1, 7, 63, 64, 65, 300):
            idx = np.argsort(_u(500 + n, n_all), kind="stable")[:n]
            sub = {k: (v[idx] if isinstance(v, np.ndarray) else v) for k, v in full.items()}
            self.check(f"species_groups subset {n}", fast._ef.species_groups(**sub))

    def test_one_tree_the_same_alone_and_in_a_batch(self):
        """F3 (Codex on PR #1545: 36.414 N 4.626 E, 0.50 vs 0.00): the town palms' sea flags were read at the point
        under 64 trees and at the MAP_Q grid point from 64 on, so a tree's group depended on the batch. A built
        Csa broadleaf candidate whose sea flag differs between its point and its grid point."""
        lat, lon = 36.4141, 4.6262
        self.assertNotEqual(bool(_sea(lat, lon, 0.2)), bool(_sea(round(lat / 0.0025) * 0.0025,
                                                                  round(lon / 0.0025) * 0.0025, 0.2)),
                            "precondition: the point and its grid point read differently")
        for n in (1, 64):
            a = _args(7, np.full(n, lat), np.full(n, lon), elev_on=False)
            a.update(group=np.zeros(n, np.uint8), lcls=np.full(n, 50, np.uint8), koppen=np.full(n, 8, np.int64),
                     u_palm=np.full(n, 0.12), eco_raw=np.zeros(n, np.int64), eco=np.zeros(n, np.int64),
                     bio=np.full(n, 4, np.int64), realm=np.full(n, 5, np.int64))
            out = fast._ef.species_groups(**a)
            self.assertEqual(len(set(out.tolist())), 1)
            if n == 1:
                alone = int(out[0])
            else:
                self.assertEqual(int(out[0]), alone, "a tree's group depends on the batch size")

    def test_genus_shape_checked_per_axis(self):
        # (P3: (7, n) has 7n items too; its rows were misread)
        a = _args(8, np.full(14, 50.0), np.full(14, 10.0))
        a["treegenus"] = np.ascontiguousarray(a["treegenus"].T)
        with self.assertRaisesRegex(ValueError, "treegenus"):
            fast._ef.species_groups(**a)

    def test_short_koppen_reply_is_a_value_error(self):
        # (P3: a reply shorter than the candidates panicked: PanicException, not an error the caller can handle)
        n = 8
        # (group, lat, lon, lcls, coast, u: coast_palms' six arrays before the callback; Codex slice B r1 P2: an
        # eighth argument made this a TypeError before the kernel ran)
        args = (np.zeros(n, np.uint8), np.full(n, 5.0), np.full(n, 10.0), np.full(n, 10, np.uint8),
                np.ones(n, bool), np.zeros(n))
        with self.assertRaisesRegex(ValueError, "coast_palms"):
            fast._ef.coast_palms(*args, lambda a, b: np.ones(len(a) - 1, np.int64))
        out = fast._ef.coast_palms(*args, lambda a, b: np.ones(len(a), np.int64))
        self.assertEqual(out.tolist(), [5] * n)

    def test_conifer_share_and_odds(self):
        a = _inputs(3)
        share = fast._ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"], ECO_SETS[0])
        self.check("conifer_share", share)
        self.check("conifer_share north=False", fast._ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], None,
                                                                       ECO_SETS[0]))
        self.check("conifer_odds", fast._ef.conifer_odds(share, a["height"], None))
        self.check("conifer_odds is_tree", fast._ef.conifer_odds(share, a["height"], a["u_broad"] < 0.8))
        self.check("conifer_odds no trees", fast._ef.conifer_odds(share, a["height"], np.zeros(share.size, bool)))

    def test_veteran_oaks_open_groups_coast_palms(self):
        a = _inputs(4)
        g = np.where(a["u_broad"] < 0.5, 27, 0).astype(np.uint8)
        self.check("veteran_oaks", fast._ef.veteran_oaks(g, a["height"], a["lat"], a["lcls"], a["u_conifer"],
                                                         a["u_snag"]))
        self.check("open_groups", fast._ef.open_groups(g, a["u_palm"] < 0.3))
        g = np.where(a["u_alt"] < 0.5, 0, 10).astype(np.uint8)

        def koppen(la, lo):
            return np.ascontiguousarray(_pick(9, len(la), range(0, 31)), np.int64)
        self.check("coast_palms", fast._ef.coast_palms(g, a["lat"], a["lon"], a["lcls"], a["u_snag"] < 0.2,
                                                       a["u_palm"], koppen))

    def test_any_memory_order_reads_the_same(self):
        """Codex slice B r1 P2: a Fortran-order genus array (a valid (n, 7) array) was read in memory order, its rows
        misread (one tree's spruce another's pine); a strided view was refused. Any layout reads the logical values."""
        a = _inputs(5)
        want = fast._ef.species_groups(**a)
        f = dict(a, treegenus=np.asfortranarray(a["treegenus"]))
        np.testing.assert_array_equal(fast._ef.species_groups(**f), want, "Fortran-order treegenus")
        s = dict(a, lat=np.repeat(a["lat"], 2)[::2], u_conifer=np.repeat(a["u_conifer"], 2)[::2])
        self.assertFalse(s["lat"].flags.c_contiguous)
        np.testing.assert_array_equal(fast._ef.species_groups(**s), want, "strided views")
        # (Codex's witness: two European conifers, all Picea, u_conifer 0.5: spruces both, whatever the layout. Codex r2
        # P3: the hashed biomes turned the second into a western pine ([30, 4]): both biomes are temperate conifer
        # (5) and both realms Palearctic (5) now, so the claim is the assertion)
        b = _args(11, np.full(2, 60.0), np.full(2, 20.0), elev_on=False, stand_on=False)
        tg = np.zeros((2, 7))
        tg[:, 1] = 1.0
        b.update(group=np.full(2, 1, np.uint8), lcls=np.full(2, 10, np.uint8), koppen=np.full(2, 26, np.int64),
                 u_conifer=np.full(2, 0.5), u_snag=np.ones(2), eco_raw=np.zeros(2, np.int64),
                 eco=np.zeros(2, np.int64), bio=np.full(2, 5, np.int64), realm=np.full(2, 5, np.int64), treegenus=tg)
        c_order = fast._ef.species_groups(**b)
        self.assertEqual(c_order.tolist(), [30, 30], "two spruces")
        np.testing.assert_array_equal(fast._ef.species_groups(**dict(b, treegenus=np.asfortranarray(tg))), c_order)

    def test_odd_bool_bytes_read_as_true(self):
        """Codex slice B r1 P2: numpy's bool arrays can hold bytes other than 0 and 1 (a view over uint8): numpy
        counts them true; Rust's bool cannot hold them (undefined behaviour). The kernels read any nonzero byte as
        true: the inputs (open_, is_tree, coast) and the sea callback's reply."""
        raw = np.array([0, 2, 255, 1, 128, 0, 64, 3], np.uint8)
        odd, norm = raw.view(bool), raw != 0
        n = raw.size
        g = np.full(n, 0, np.uint8)
        np.testing.assert_array_equal(fast._ef.open_groups(g, odd), fast._ef.open_groups(g, norm))
        share, h = np.full(n, 0.5), np.linspace(2.0, 30.0, n)
        np.testing.assert_array_equal(fast._ef.conifer_odds(share, h, odd), fast._ef.conifer_odds(share, h, norm))
        cp = (np.zeros(n, np.uint8), np.full(n, 5.0), np.full(n, 10.0), np.full(n, 10, np.uint8))

        def kop(a, b):
            return np.ones(len(a), np.int64)
        np.testing.assert_array_equal(fast._ef.coast_palms(*cp, odd, np.zeros(n), kop),
                                      fast._ef.coast_palms(*cp, norm, np.zeros(n), kop))
        self.assertEqual(fast._ef.coast_palms(*cp, odd, np.zeros(n), kop).tolist(),
                         [5 if b else 0 for b in norm], "every nonzero byte a coast")
        a = _inputs(6)

        def sea_odd(lat, lon, deg):
            return np.where(_sea(lat, lon, deg), 2, 0).astype(np.uint8).view(bool)
        np.testing.assert_array_equal(fast._ef.species_groups(**dict(a, sea=sea_odd)), fast._ef.species_groups(**a))

    def test_callback_changing_an_input_array(self):
        """Codex slice B r1 P1: the kernels held numpy borrows of their inputs while the Python callbacks ran; a
        callback that changes a borrowed array's dtype in place (its strides 8 -> 1) made the borrow's release miss
        its key: a panic inside numpy's extern "C" release, the process aborted. The kernels own copies of their
        inputs before any callback: the callback's change neither aborts nor changes the result."""
        out = self._isolated("""
            n = 8
            u = np.zeros(n)
            def koppen(a, b):
                u.dtype = np.uint8              # (the caller's u, under the kernel)
                return np.ones(len(a), np.int64)
            g = ef.coast_palms(np.zeros(n, np.uint8), np.full(n, 5.0), np.full(n, 10.0), np.full(n, 10, np.uint8),
                               np.ones(n, bool), u, koppen)
            print("coast_palms", g.tolist())
            lat, lon = 36.4141, 4.6262
            a = T._args(7, np.full(1, lat), np.full(1, lon), elev_on=False)
            a.update(group=np.zeros(1, np.uint8), lcls=np.full(1, 50, np.uint8), koppen=np.full(1, 8, np.int64),
                     u_palm=np.full(1, 0.12), eco_raw=np.zeros(1, np.int64), eco=np.zeros(1, np.int64),
                     bio=np.full(1, 4, np.int64), realm=np.full(1, 5, np.int64))
            want = ef.species_groups(**a).tolist()
            calls = []
            def sea(la, lo, deg):
                calls.append(deg)
                for k in ("lat", "u_palm", "group", "koppen", "treegenus"):
                    a[k].dtype = np.uint8       # (every input the kernel reads after the callback)
                return T._sea(la, lo, deg)
            a["sea"] = sea
            got = ef.species_groups(**a).tolist()
            print("species_groups", got == want, len(calls) > 0)
        """).stdout
        self.assertIn("coast_palms " + str([5] * 8), out)
        self.assertIn("species_groups True True", out)

    def test_huge_id_sequences_are_refused(self):
        """Codex slice B r1 P1: north_ids and eco_sets were converted by PyO3's Vec extraction, which reserves the
        sequence's reported length first: a 48-byte Python object claiming 2**57 items asked for an exbibyte (the
        process aborts on the failed allocation). The ID lists are bounded lists or tuples: anything else, or longer,
        is a TypeError or ValueError before any allocation."""
        out = self._isolated("""
            class Huge:
                def __len__(self):
                    return 1 << 57
                def __getitem__(self, i):
                    if i >= (1 << 57):
                        raise IndexError(i)
                    return 0
            a = T._inputs(3)
            n = 50
            a = {k: (v[:n] if isinstance(v, np.ndarray) else v) for k, v in a.items()}
            calls = {
                "conifer_share Huge": lambda: ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"],
                                                               Huge()),
                "conifer_share long": lambda: ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"],
                                                               list(range(100000))),
                "eco_sets inner Huge": lambda: ef.species_groups(**dict(a, eco_sets=[Huge(), [], [], []])),
                "eco_sets outer Huge": lambda: ef.species_groups(**dict(a, eco_sets=Huge())),
                "eco_sets long": lambda: ef.species_groups(**dict(a, eco_sets=[[1], [2], [3], list(range(100000))])),
                "eco_sets three": lambda: ef.species_groups(**dict(a, eco_sets=[[1], [2], [3]])),
            }
            for name, call in calls.items():
                try:
                    call()
                    print(name, "accepted")
                except (TypeError, ValueError) as e:
                    print(name, "refused", type(e).__name__)
            print("tuples", ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"], (701, 702)).size)
        """).stdout
        for name in ("conifer_share Huge", "conifer_share long", "eco_sets inner Huge", "eco_sets outer Huge",
                     "eco_sets long", "eco_sets three"):
            self.assertIn(name + " refused", out, out)
        self.assertIn("tuples 50", out)

    def test_inputs_are_fixed(self):
        # (the hashes themselves: a change here, not in the rules, would move every digest above)
        self.assertEqual(_digest(_u(1, 1000)), "<f8[1000]:" + GOLDEN_U)


class InputLayerTest(_Kernels):
    """The validated-input layer (pyin.rs; Codex slice B r2: P1 allocation before validation, P2 packed fields
    misread, P2 Python run by conversions): design tq1545-b-design.md section 7 A1-A10 (A10 is the two-Picea
    assertion in SpeciesTest.test_any_memory_order_reads_the_same)."""

    def _refused(self, cls, name, arg, call, kw, say_arg=True):
        """call(kw) raises exactly cls (not a subclass, not PanicException), its message naming the kernel (and arg)."""
        try:
            call(kw)
        except BaseException as e:   # noqa: B902
            self.assertIs(type(e), cls, f"{name} {arg}: {type(e).__name__}: {e}")
            self.assertTrue(str(e).startswith(f"{name}: "), f"the message names the kernel: {e}")
            if say_arg:
                self.assertRegex(str(e), rf"^{name}: {re.escape(arg)}\b", "the message names the argument")
            return
        self.fail(f"{name} {arg}: accepted")

    def test_a1_broadcast_rejected_before_any_copy(self):
        """P1 witness: a 1-tree conifer_share with one argument a 2,000,000-item broadcast (16 MB if copied): a
        ValueError and the peak resident memory grows under 1 MiB (e981b9492: 15.5 MiB, the copy made first). Each
        position in its own process (ru_maxrss is a high-water mark)."""
        if not sys.platform.startswith("linux"):
            self.skipTest("ru_maxrss in KiB: Linux")
        for arg in ("m", "lat", "lon", "eco_raw"):
            with self.subTest(arg=arg):
                out = self._isolated(f"""
                    import resource
                    kw = dict(m=np.full(1, 0.5), lat=np.full(1, 60.0), lon=np.full(1, 10.0), eco_raw=np.full(1, 701),
                              north_ids=[701])
                    for _ in range(3):              # (warm: the refusal's own first-use costs)
                        try:
                            ef.conifer_share(**dict(kw, lat=np.full(2, 60.0)))
                        except ValueError:
                            pass
                    kw[{arg!r}] = np.broadcast_to(kw[{arg!r}][:1], (2_000_000,))
                    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    try:
                        ef.conifer_share(**kw)
                        r = "accepted"
                    except BaseException as e:
                        r = type(e).__name__
                    print("P1", r, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before)
                """).stdout
                m = re.search(r"P1 (\w+) (-?\d+)", out)
                self.assertIsNotNone(m, out)
                self.assertEqual(m.group(1), "ValueError", out)
                self.assertLess(int(m.group(2)), 1024, f"{arg}: peak RSS grew {m.group(2)} KiB before the refusal")

    def test_a2_every_array_argument_refused_alike(self):
        """Every array argument of every entry point, the others valid, replaced by: one item longer, one more axis,
        another dtype (float32, int32, object, big-endian float64), a list, an ndarray subclass, a packed structured
        field (stride 9) and an unaligned view: the class of the design's table, the message naming the kernel and
        argument. 1-byte items (uint8, bool) have no packing or alignment to get wrong: those read as the valid
        array."""
        base = _entry_points()
        for name, args in ARRAYS.items():
            want = _call(name, base[name])
            for arg in args:
                for variant, make, cls in BAD:
                    kw = _entry_points()[name]
                    x = make(kw[arg])
                    if variant == "unaligned" and kw[arg].dtype.itemsize > 1:
                        self.assertFalse(x.flags.aligned, "precondition: an unaligned view")
                    kw[arg] = x
                    with self.subTest(kernel=name, arg=arg, variant=variant):
                        if variant in ("packed field", "unaligned") and base[name][arg].dtype.itemsize == 1:
                            np.testing.assert_array_equal(_call(name, kw), want)
                        else:
                            # (a longer first array sets the batch: the next argument is the one refused)
                            self._refused(cls, name, arg, lambda k: _call(name, k), kw,
                                          say_arg=not (variant == "longer" and arg == args[0]))

    def test_a3_packed_fields_refused_not_misread(self):
        """P2 witness (Codex r2): a float64 field followed by a uint8 field has a 9-byte stride; numpy-rs divided it
        by 8 and read [0.1, -3.65e46, 4.67e-62]; a Koppen reply as such a field read [5, 0, 0] for [5, 5, 5]."""
        s = np.zeros(3, [("x", "<f8"), ("y", "u1")])
        s["x"] = [0.1, 0.2, 0.3]
        args = (np.full(3, 60.0), np.full(3, 10.0), None, [701])
        with self.assertRaisesRegex(ValueError, r"^conifer_share: m\b"):
            fast._ef.conifer_share(s["x"], *args)
        np.testing.assert_array_equal(fast._ef.conifer_share(np.ascontiguousarray(s["x"]), *args),
                                      fast._ef.conifer_share(np.array([0.1, 0.2, 0.3]), *args))
        cp = _coast_fixture(3)

        def kop(a, b):
            r = np.zeros(len(a), [("k", "<i8"), ("y", "u1")])
            r["k"] = 1
            return r["k"]
        with self.assertRaisesRegex(ValueError, r"^coast_palms: the koppen callback's reply"):
            fast._ef.coast_palms(**dict(cp, koppen=kop))
        self.assertEqual(fast._ef.coast_palms(**cp).tolist(), [5, 5, 5])

    def test_a4_valid_layouts_read_as_their_copies(self):
        """Reversed, every third item, an aligned struct's field (stride 16), a zero-stride broadcast of the right
        length: every array of every entry point at once, the output equal to the contiguous copies'. The genus
        matrix also Fortran-order and every second column. A packed bool field (1-byte items: any stride) as open_,
        coast, is_tree and as the sea reply."""
        for layout, f in (("reversed", _rev), ("step 3", _step3), ("struct field", _field16),
                          ("broadcast", lambda x: _huge(x, x.shape[0]))):
            for name, args in ARRAYS.items():
                kw = _entry_points()[name]
                for arg in args:
                    kw[arg] = f(kw[arg])
                with self.subTest(layout=layout, kernel=name):
                    self.assertFalse(any(kw[a].flags.c_contiguous for a in args), "precondition: no contiguous array")
                    copies = {k: (np.ascontiguousarray(v) if isinstance(v, np.ndarray) else v) for k, v in kw.items()}
                    np.testing.assert_array_equal(_call(name, kw), _call(name, copies))
        sg = _entry_points()["species_groups"]
        want = _call("species_groups", sg)
        tg = sg["treegenus"]
        for layout, g in (("Fortran", np.asfortranarray(tg)), ("every second column", np.repeat(tg, 2, axis=1)[:, ::2])):
            with self.subTest(genus=layout):
                np.testing.assert_array_equal(_call("species_groups", dict(sg, treegenus=g)), want)
        for name, arg in (("open_groups", "open_"), ("coast_palms", "coast"), ("conifer_odds", "is_tree")):
            kw = _entry_points()[name]
            with self.subTest(packed_bool=f"{name} {arg}"):
                self.assertEqual(_packed(kw[arg]).strides, (2,))   # 1-byte item + 1 pad byte
                np.testing.assert_array_equal(_call(name, dict(kw, **{arg: _packed(kw[arg])})), _call(name, kw))
        fx = _sea_fixture()

        def sea_packed(la, lo, d):
            return _packed(np.ascontiguousarray(_sea(la, lo, d), bool))
        np.testing.assert_array_equal(fast._ef.species_groups(**dict(fx, sea=sea_packed)),
                                      fast._ef.species_groups(**fx))

    def test_a5_no_python_runs_in_the_checks(self):
        """P2 witness (Codex r2): an ID whose __index__ rewrote eco_raw changed the share ([0.43] -> [0.5]); a coast
        ndarray subclass whose __array_finalize__ rewrote u changed the palms ([5, 5] -> [0, 0]). Exact types only:
        both are TypeErrors, the hooks never run, the inputs unchanged. Also refused: True, np.int64 and int subclasses
        as IDs, list subclasses as ID lists, np.True_ / 1 / an object with __bool__ as has_elev."""
        hits = []
        m, lat, lon = np.full(1, 0.5), np.full(1, 60.0), np.full(1, 10.0)
        eco_raw = np.full(1, 701, np.int64)

        class Idx:
            def __index__(self):
                hits.append("index")
                eco_raw[:] = 0
                return 701
        with self.assertRaisesRegex(TypeError, r"^conifer_share: north_ids\b"):
            fast._ef.conifer_share(m, lat, lon, eco_raw, [Idx()])
        self.assertEqual((hits, eco_raw.tolist()), ([], [701]), "__index__ ran")

        class Coast(np.ndarray):
            armed = False

            def __array_finalize__(self, obj):
                if Coast.armed:
                    hits.append("finalize")
                    u[:] = 1.0
        cp = _coast_fixture(2)
        u = cp["u"]
        coast = cp["coast"].view(Coast)
        Coast.armed = True
        try:
            with self.assertRaisesRegex(TypeError, r"^coast_palms: coast\b"):
                fast._ef.coast_palms(**dict(cp, coast=coast))
        finally:
            Coast.armed = False
        self.assertEqual((hits, u.tolist()), ([], [0.0, 0.0]), "__array_finalize__ ran")

        class IntSub(int):
            pass

        class ListSub(list):
            pass
        for what, ids in (("True", [True]), ("np.int64", [np.int64(701)]), ("int subclass", [IntSub(701)]),
                          ("list subclass", ListSub([701]))):
            with self.subTest(north_ids=what):
                with self.assertRaisesRegex(TypeError, r"^conifer_share: north_ids\b"):
                    fast._ef.conifer_share(m, lat, lon, eco_raw, ids)
        sg = _entry_points()["species_groups"]
        for what, sets in (("outer list subclass", ListSub([list(s) for s in ECO_SETS])),
                           ("inner list subclass", [ListSub(ECO_SETS[0])] + [list(s) for s in ECO_SETS[1:]])):
            with self.subTest(eco_sets=what):
                with self.assertRaisesRegex(TypeError, r"^species_groups: eco_sets\b"):
                    fast._ef.species_groups(**dict(sg, eco_sets=sets))

        class Truthy:
            def __bool__(self):
                hits.append("bool")
                return True
        for what, flag in (("np.True_", np.True_), ("1", 1), ("__bool__", Truthy())):
            with self.subTest(has_elev=what):
                with self.assertRaisesRegex(TypeError, r"^species_groups: has_elev\b"):
                    fast._ef.species_groups(**dict(sg, has_elev=flag))
        self.assertEqual(hits, [], "a hook ran")

    def test_a6_genus_shape_per_axis(self):
        sg = _entry_points()["species_groups"]
        n = sg["group"].size
        for what, g in (("(7, n)", np.ascontiguousarray(sg["treegenus"].T)), ("(n, 6)", np.zeros((n, 6))),
                        ("(n, 7, 1)", np.zeros((n, 7, 1))), ("1-D", np.zeros(n * 7))):
            with self.subTest(genus=what):
                with self.assertRaisesRegex(ValueError, r"^species_groups: treegenus\b"):
                    fast._ef.species_groups(**dict(sg, treegenus=g))
        b = np.broadcast_to(np.float64(np.nan), (n, 7))
        np.testing.assert_array_equal(fast._ef.species_groups(**dict(sg, treegenus=b)),
                                      fast._ef.species_groups(**dict(sg, treegenus=np.full((n, 7), np.nan))))

    def test_a7_callback_replies_validated(self):
        """The sea (bool[k]) and koppen (int64[k]) replies are validated like inputs before they are read: short, long,
        one more axis, another dtype, a subclass, a list, None. The kernel's inputs are unchanged after."""
        replies = (("short", lambda r: r[:-1], ValueError), ("long", lambda r: np.concatenate([r, r[:1]]), ValueError),
                   ("one more axis", lambda r: r.reshape(-1, 1), ValueError),
                   ("int8", lambda r: r.astype(np.int8), TypeError), ("int32", lambda r: r.astype(np.int32), TypeError),
                   ("subclass", lambda r: r.view(_Sub), TypeError), ("list", lambda r: r.tolist(), TypeError),
                   ("None", lambda r: None, TypeError))
        for kernel, key, fix, good in (("species_groups", "sea", _sea_fixture, lambda la, lo, d: _sea(la, lo, d)),
                                       ("coast_palms", "koppen", _coast_fixture,
                                        lambda la, lo: np.ones(len(la), np.int64))):
            for what, bad, cls in replies:
                kw = fix()
                before = {k: v.copy() for k, v in kw.items() if isinstance(v, np.ndarray)}
                calls = []

                def cb(*a, bad=bad, good=good, calls=calls):
                    calls.append(len(a[0]))
                    return bad(np.ascontiguousarray(good(*a)))
                kw[key] = cb
                with self.subTest(reply=f"{kernel} {what}"):
                    with self.assertRaisesRegex(cls, rf"^{kernel}: the {key} callback's reply"):
                        _call(kernel, kw)
                    self.assertTrue(calls and calls[0] > 0, "the callback ran with points")
                    for k, v in before.items():
                        np.testing.assert_array_equal(kw[k], v, f"{k} changed")

    def test_a8_the_batch_cap(self):
        n = getattr(fast._ef, "SPECIES_MAX_BATCH", None)
        self.assertEqual(n, MAX_BATCH, "earthfast.SPECIES_MAX_BATCH")
        g = np.broadcast_to(np.uint8(27), (MAX_BATCH,))
        self.assertEqual(fast._ef.open_groups(g, np.broadcast_to(np.False_, (MAX_BATCH,))).size, MAX_BATCH)
        for what, kw in (("open_groups", lambda m: (np.broadcast_to(np.uint8(27), (m,)),
                                                    np.broadcast_to(np.False_, (m,)))),
                         ("conifer_odds", lambda m: (np.broadcast_to(np.float64(0.5), (m,)),
                                                     np.broadcast_to(np.float64(10.0), (m,))))):
            with self.subTest(kernel=what):
                with self.assertRaisesRegex(ValueError, rf"^{what}: .*SPECIES_MAX_BATCH"):
                    getattr(fast._ef, what)(*kw(MAX_BATCH + 1))

    def test_a9_source_lint(self):
        """The phase rule in the source: species.rs (before its tests) reads no caller object itself (no numpy borrow
        API, no extraction, no unsafe), makes no infallible caller-sized buffer, calls Python in the two callback
        adapters only; pyin.rs calls no Python and holds exactly the two reviewed unsafe blocks."""
        sp, pi = SRC / "species.rs", SRC / "pyin.rs"
        if not sp.exists():
            self.skipTest(f"no sources at {SRC}")
        self.assertTrue(pi.exists(), "pyin.rs: the validated-input layer")
        code = _rust_code(sp)
        for bad in (r"readonly", r"\bas_array\b", r"\bas_slice\b", r"\bcast_array\b", r"\.extract\b", r"\bvec!",
                    r"\.collect\b", r"\.to_vec\(", r"\bwith_capacity\b", r"\bunsafe\b", r"\.call\(",
                    r"\bcall_method", r"\bcall0\b", r"PyReadonlyArray", r"\w+\s*:\s*(Option<)?&?\s*Bound<'\w+,\s*PyArray"):
            with self.subTest(species_rs=bad):
                self.assertIsNone(re.search(bad, code, re.I if bad == "readonly" else 0),
                                  f"species.rs: {bad}: {re.findall('.*' + bad + '.*', code)[:3]}")
        self.assertEqual(len(re.findall(r"\.call1\(", code)), 2, "call1: the sea and koppen adapters only")
        self.assertIn("pyin::", code)
        pc = _rust_code(pi)
        for bad in (r"\.call\w*\(", r"\bgetattr\b", r"\bimport\b", r"\bdetach\b", r"unsafe\s+(fn|impl|trait)"):
            with self.subTest(pyin_rs=bad):
                self.assertIsNone(re.search(bad, pc), f"pyin.rs: {bad}")
        self.assertEqual(len(re.findall(r"\bunsafe\s*\{", pc)), 2, "pyin.rs: the two reviewed unsafe blocks")
        self.assertEqual(len(re.findall(r"\bunsafe\b", pc)), 2)
        # (Fable F1: rust-numpy's lazy cells fill first, before cast_exact and any array field read; every array read
        # goes through exact_array)
        m = re.search(r"fn exact_array\b[^{]*\{\s*([^;]*;)", pc)
        self.assertIsNotNone(m, "pyin.rs: exact_array")
        self.assertRegex(m.group(1), r"^let _ = npyffi::is_numpy_2\(ob\.py\(\)\);$", "exact_array's first statement")
        self.assertEqual(len(re.findall(r"\bexact_array::<", pc)), 2, "exact_array: from arr1 and arr2 only")
        self.assertEqual(len(re.findall(r"cast_exact::<PyUntypedArray>", pc)), 1, "one ndarray type check")

    def test_a11_random_views_read_as_their_copies(self):
        """Property test (coordinator ruling: negative and zero strides are accepted and read in logical order; only a
        stride that is not a multiple of the item size is refused). Fixed seed; every trial picks a batch length
        (0 included) and, for EVERY array argument of the entry point, one random view: contiguous, reversed, a
        positive or negative step of 2..5 (out of a larger buffer at a random start), a zero-stride broadcast, an
        empty slice of a longer array; the genus matrix also transposed / Fortran, rows or columns reversed, a column
        step. The result must equal the result on np.ascontiguousarray of the same views, or both raise the same
        ValueError / TypeError: never a different value, never another class, never an abort."""
        rng = np.random.default_rng(1545)

        def stepped(x, k):
            """x's values at a stride of k items (k < 0: walking backwards), inside a larger buffer."""
            n = x.shape[0]
            a, step = abs(k), (1 if k > 0 else -1) * abs(k)
            start = int(rng.integers(0, 3))
            buf = np.zeros((start + a * max(n, 1) + int(rng.integers(0, 3)),) + x.shape[1:], x.dtype)
            idx = start + a * np.arange(n)
            if k < 0:
                idx = idx[::-1]
            buf[idx] = x
            v = buf[idx[0]::step][:n] if n else buf[start::step][:0]
            assert v.shape == x.shape and v.strides[0] == step * buf.strides[0], (v.shape, v.strides)
            return v

        def view1(x):
            r = int(rng.integers(0, 6))
            if r == 0:
                return x, "contiguous"
            if r == 1:
                return x[::-1].copy()[::-1], "reversed"
            if r == 2:
                k = int(rng.integers(2, 6)) * (1 if rng.integers(0, 2) else -1)
                return stepped(x, k), f"step {k}"
            if r == 3:
                return np.broadcast_to(x[:1] if x.shape[0] else x, x.shape), "broadcast"
            if r == 4:
                return np.concatenate([x, x])[x.shape[0]:][::-1].copy()[::-1], "tail reversed"
            return np.concatenate([x[:0], x, x])[:x.shape[0]], "head of longer"

        def view_genus(g):
            r = int(rng.integers(0, 6))
            return [(g, "contiguous"), (np.asfortranarray(g), "Fortran"),
                    (np.ascontiguousarray(g.T).T, "transposed"), (g[::-1].copy()[::-1], "rows reversed"),
                    (g[:, ::-1].copy()[:, ::-1], "columns reversed"),
                    (np.repeat(g, 3, axis=1)[:, ::3], "column step 3")][r]

        trials = 0
        for trial in range(24):
            n = int(rng.choice([0, 1, 2, 7, 63, 64, 65]))
            for name, args in ARRAYS.items():
                kw = _entry_points(n=n, seed=300 + trial)[name]
                picked = []
                for arg in args:
                    if arg == "treegenus":
                        kw[arg], how = view_genus(kw[arg])
                    else:
                        kw[arg], how = view1(kw[arg])
                    picked.append(f"{arg}={how}")
                copies = {k: (np.ascontiguousarray(v) if isinstance(v, np.ndarray) else v) for k, v in kw.items()}
                with self.subTest(trial=trial, n=n, kernel=name, views=", ".join(picked)):
                    try:
                        want = _call(name, copies)
                    except (ValueError, TypeError) as e:
                        with self.assertRaises(type(e)):
                            _call(name, kw)
                        continue
                    np.testing.assert_array_equal(_call(name, kw), want)
                    trials += 1
        self.assertGreater(trials, 100, "most trials must run the kernel, not refuse it")

    def test_a12_zero_size_views(self):
        """Zero-length batches in every layout (a 0-long slice, reversed, a negative step, a broadcast of 0, genus
        (0, 7) Fortran / transposed): every entry point returns an empty result equal to the contiguous copies'."""
        for layout, f in (("slice", lambda x: np.concatenate([x, x])[3:3]),
                          ("reversed", lambda x: x[::-1][:0]),
                          ("negative step", lambda x: np.concatenate([x, x])[::-2][:0]),
                          ("broadcast", lambda x: np.broadcast_to(x[:1], (0,) + x.shape[1:]))):
            for name, args in ARRAYS.items():
                kw = _entry_points(n=4)[name]
                for arg in args:
                    kw[arg] = f(kw[arg])
                    self.assertEqual(kw[arg].shape[0], 0)
                with self.subTest(layout=layout, kernel=name):
                    copies = {k: (np.ascontiguousarray(v) if isinstance(v, np.ndarray) else v) for k, v in kw.items()}
                    got = _call(name, kw)
                    self.assertEqual(got.size, 0)
                    np.testing.assert_array_equal(got, _call(name, copies))
        sg = _entry_points(n=0)["species_groups"]
        for layout, g in (("Fortran", np.asfortranarray(np.zeros((0, 7)))), ("transposed", np.zeros((7, 0)).T),
                          ("broadcast", np.broadcast_to(np.nan, (0, 7)))):
            with self.subTest(genus=layout):
                self.assertEqual(_call("species_groups", dict(sg, treegenus=g)).size, 0)


class SpeciesAbortTest(_Kernels):
    """Design section 7 B: the cases that abort the process (a failed infallible allocation, a panic in numpy's
    extern "C" borrow release), one per subprocess on the DEBUG cdylib BNGE_EARTHFAST_DEBUG names. A case fails on a
    nonzero exit (negative: a signal on Linux; 0xC0000409 / 0xC0000005 on Windows), PanicException, or another
    class than its own."""

    @classmethod
    def setUpClass(cls):
        if not DEBUG_LIB:
            raise unittest.SkipTest("BNGE_EARTHFAST_DEBUG unset: the abort cases need a debug cdylib (debug "
                                    "assertions and overflow checks: the slice's impl note has the build command)")
        if not Path(DEBUG_LIB).is_file():
            raise AssertionError(f"BNGE_EARTHFAST_DEBUG={DEBUG_LIB}: no such file")
        super().setUpClass()

    def _case(self, name, expect, rlimit_mb=None):
        r = self._isolated(f"T._run_abort_case({name!r})\n", lib=DEBUG_LIB, rlimit_mb=rlimit_mb, check=False)
        tail = r.stderr[-2000:]
        self.assertEqual(r.returncode, 0, f"{name}: the process ended with {r.returncode} (an abort): {tail}")
        m = re.search(rf"^RESULT {re.escape(name)} (ok|refused) (\S+)$", r.stdout, re.M)
        self.assertIsNotNone(m, f"{name}: no result: {r.stdout[-500:]} {tail}")
        got = "ok" if m.group(1) == "ok" else m.group(2)
        self.assertNotEqual(got, "PanicException", f"{name}: a panic: {tail}")
        self.assertEqual(got, expect, f"{name}: {tail}")

    def _cases(self, prefix):
        cases = {k: v for k, v in _abort_cases().items() if k.startswith(prefix + " ")}
        self.assertTrue(cases)
        for name, (_, expect) in cases.items():
            with self.subTest(case=name):
                self._case(name, expect)

    def test_a_every_argument_as_a_2_40_broadcast(self):
        self._cases("a")

    def test_b_genus_huge_shapes(self):
        self._cases("b")

    def test_c_huge_callback_replies(self):
        self._cases("c")

    def test_d_callbacks_change_inputs(self):
        self._cases("d")

    def test_e_at_the_cap_without_the_memory(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("RLIMIT_AS: Linux")
        for name, (_, expect) in _abort_cases().items():
            if name.startswith("e "):
                self._case(name, expect, rlimit_mb=64)

    def test_f_callbacks_raise_reply_wrong_reenter_collect(self):
        self._cases("f")

    def test_g_first_call_lazy_init_window(self):
        """F1 of the slice B soundness review (Fable): on the first array argument in a fresh process, rust-numpy's
        lazy API_VERSION released the GIL between the dtype check and the reads of shape / strides / data, so a
        thread retyping the array in place got it accepted with another dtype's layout (oob: 7 bytes read past a
        1-byte buffer). One fresh process per entry point (the first argument is the only one the window could reach:
        every later one runs after the cell is filled), each kind of first argument (float64: conifer_odds share,
        conifer_share m; uint8: the four group arrays), plus the oob witness and the control (cells filled first).
        Every case must be refused with the ValueError of the array as passed: B never runs inside a call (the GIL
        is held from the first array field read to the last copy, and the one-time init now comes first)."""
        cases = [(name, "toctou") for name in KERNELS] + [("conifer_odds", "oob")]
        cases += [(name, "control") for name in KERNELS]
        for name, mode in cases:
            with self.subTest(case=f"{name} {mode}"):
                r = self._isolated(f"T._run_lazy_window_case({name!r}, {mode!r})\n", lib=DEBUG_LIB, check=False)
                tail = r.stderr[-2000:]
                self.assertEqual(r.returncode, 0, f"{name} {mode}: the process ended with {r.returncode}: {tail}")
                m = re.search(rf"^RESULT {name} {mode} (ok|refused) ?(\S*)$", r.stdout, re.M)
                self.assertIsNotNone(m, f"{name} {mode}: no result: {r.stdout[-500:]} {tail}")
                self.assertRegex(r.stdout, r"(?m)^MUTATED \S+$", f"{name} {mode}: thread B did not run")
                got = "ok" if m.group(1) == "ok" else m.group(2)
                self.assertEqual(got, "ValueError", f"{name} {mode}: B ran inside the call ({r.stdout.strip()}): "
                                                    f"{tail}")


GOLDEN_U ='c7c35df565d046261d90238b'


if __name__ == "__main__":
    unittest.main()
