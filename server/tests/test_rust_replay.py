"""The Rust ports of PRs 2144-2210 (geodesy, gravity, map cells, tile packs, remembered 404s, place details, rail and
lane tags, road tags, wind turbines, world props, the download cache's index, dataset sessions and manifests, the
companion feed, the CDN's switches) against the answers of the Python they replaced: every case below was run with the
server of 4313d1103, before the ports, and its result kept in fixtures/rust_replay.json as a hash of the exact value
(types, order, every bit of a float, the type of an exception).

    python server/tests/test_rust_replay.py              # the cases that differ
    python server/tests/test_rust_replay.py --record     # only ever with the old Python: see above
    python server/tests/test_rust_replay.py --dump F     # every case's value as text, to compare two servers
"""
import asyncio
import collections
import dataclasses
import gzip
import hashlib
import json
import logging
import math
import os
import random
import struct
import sys
import tempfile
import time
import traceback
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.environ.get("RUST_REPLAY_SERVER") or os.path.dirname(HERE)
sys.path.insert(0, SERVER)

import numpy as np  # noqa: E402

GOLDEN = os.path.join(HERE, "fixtures", "rust_replay.json")
GROUPS = {}
FILES = ("missindex", "cache", "pagesdata")     # (recorded on Linux: other paths and file rules on Windows)


def group(f):
    GROUPS[f.__name__] = f
    return f


def canon(v):
    """The exact value as text: types, order, float bits."""
    if v is None or isinstance(v, (bool, str, bytes, bytearray)):
        return repr(v)
    if isinstance(v, memoryview):
        return "mv" + v.tobytes().hex()
    if isinstance(v, np.ndarray):
        if v.dtype == object:
            return f"nd{v.shape}O{canon(v.tolist())}"
        if v.size <= 24:
            return f"nd{v.shape}{v.dtype.str}{v.tobytes().hex()}"
        return f"nd{v.shape}{v.dtype.str}#{hashlib.sha256(v.tobytes()).hexdigest()[:24]}"
    if isinstance(v, np.generic):
        return f"np{v.dtype.str}{v.tobytes().hex()}"
    if isinstance(v, float):
        return "nan" if v != v else v.hex()
    if isinstance(v, int):
        return f"{type(v).__name__}{int(v)}"
    if dataclasses.is_dataclass(v):
        return type(v).__name__ + canon([getattr(v, f.name) for f in dataclasses.fields(v)])
    if isinstance(v, tuple):
        return (type(v).__name__ if hasattr(v, "_fields") else "") + "(" + ",".join(map(canon, v)) + ")"
    if isinstance(v, list):
        return "[" + ",".join(map(canon, v)) + "]"
    if isinstance(v, dict):
        return type(v).__name__ + "{" + ",".join(f"{canon(k)}:{canon(x)}" for k, x in v.items()) + "}"
    if isinstance(v, (set, frozenset)):
        return type(v).__name__ + "<" + ",".join(sorted(map(canon, v))) + ">"
    if type(v).__name__ == "RuleTable":
        return "RuleTable" + canon([v.feature, v.value, v.start, v.end])
    raise TypeError(f"no canonical form for {type(v)}")


def call(f, *args, **kw):
    try:
        return canon(f(*args, **kw))
    except Exception as e:      # noqa: BLE001  (the kind of failure is part of the answer)
        return "!" + type(e).__name__ + ("\t" + str(e) if DUMP else "")


DUMP = False


def rnd(name):
    return random.Random("rust-replay " + name)     # (seeded by text: sha512, the same on every Python)


# --- the cases ----------------------------------------------------------------------------------
EDGE = [0.0, -0.0, 1e-300, 1e-9, 45.0, 90.0, -90.0, 180.0, -180.0, 360.0, 1e6, float("nan"), float("inf")]


@group
def geodesy():
    import geodesy as g
    r = rnd("geodesy")
    for i in range(80):
        a = (r.choice(EDGE[:9]) if i % 5 == 0 else r.uniform(-90, 90), r.uniform(-180, 180), r.uniform(-400, 9000))
        a = tuple(np.float32(v) for v in a) if i % 11 == 7 else a
        f = g.EnuFrame(*a)
        yield canon([f.lat0, f.lon0, f.h0, f.origin, f.rot])
        e, n = r.uniform(-9e3, 9e3), r.uniform(-9e3, 9e3)
        if i % 3 == 0:
            e, n = np.array([e, 1.5, -0.0]), np.array([n, 0.0, 7.0])
        yield call(f.surface_enu, e, n, lambda la, lo: la * 3.0 + lo)
    yield call(g.EnuFrame, "x", 1.0)
    yield call(g.EnuFrame(1.0, 2.0).surface_enu, 1.0, 2.0, lambda la, lo: 1 / 0)
    yield call(g.EnuFrame(1.0, 2.0).surface_enu, 1.0, None, lambda la, lo: 0.0)


@group
def gravity():
    import gravity as g
    r = rnd("gravity")
    with np.errstate(all="ignore"):
        for i in range(60):
            la, h = r.uniform(-90, 90), r.choice([0.0, 0, r.uniform(-500, 9e3), r.uniform(0, 4e5)])
            if i % 6 == 1:
                la, h = np.array([la, 0.0, -90.0, 12.5]), np.array([h, 1.0, 2.0, 3.0])
            if i % 6 == 2:
                la, h = np.float32(la), np.float32(h)
            if i % 6 == 3:
                la, h = np.array([[la], [2.0]], np.float32), np.array([1.0, h, 5.0])
            yield call(g.normal_gravity, la, h)
            yield call(g.free_air_gradient, la)
            yield call(g.normal_gravity_exact, la, h)
            yield call(g.normal_gravity_exact, la, h, True)
            x = r.uniform(0, 0.09)
            x = np.array([x, 0.0, x / 3]) if i % 4 == 1 else np.float32(x) if i % 4 == 2 else x
            yield call(g._q_series, x)
            yield call(g._qp_series, x)
        for v in EDGE + ["x", None]:
            yield call(g.normal_gravity, v)
            yield call(g.normal_gravity, 10.0, v)
            yield call(g.free_air_gradient, v)
            yield call(g.normal_gravity_exact, 10.0, v, True)
            yield call(g._q_series, v)
        yield canon(g.Q0)
        with np.load(os.path.join(HERE, "fixtures", "egm2008_n36.npz")) as f:
            z = {k: f[k] for k in f.files}
        c, s = z["c"], z["s"]
        corr = {"corr_c": z["corr_c"], "corr_s": z["corr_s"]} if "corr_c" in z else {"corr_c": c * 1e3, "corr_s": s * 1e3}
        models = [g.GravityModel(c, s, **corr), g.GravityModel(c, s, nmax=12, dtype=np.float64)]
        for m in models:
            for i in range(60):
                a = (r.choice([90.0, -90.0, 0.0]) if i % 9 == 0 else r.uniform(-90, 90), r.uniform(-180, 180),
                     r.choice([0.0, r.uniform(-500, 9e3), r.uniform(0, 5e5)]))
                yield call(m.field, *a, msl=bool(i & 1))
                yield call(m.disturbing_potential, *a)
            yield call(m.field, float("nan"), 0.0, 0.0)
            yield call(m.field, 0.0, 0.0, -6378137.0)
            yield call(m.field, 1.0, 2.0, "3")


@group
def mapcells():
    import geodesy
    import mapcells as c
    r = rnd("mapcells")
    for i in range(80):
        z = r.randrange(0, 25)
        k = c.CellKey(z, r.randrange(1 << z), r.choice([0, (1 << z) - 1, r.randrange(1 << z)]))
        for f in (k.bounds, k.center, k.quadkey, k.size_m, k.neighbours, k.__str__):
            yield call(f)
        yield canon(k.n)
        yield call(k.parent, r.randrange(0, 25))
        yield call(c.check, k)
        yield call(c.check, (z, k.x + r.choice([0, 1 << z, -1 << z]), k.y))
        la, lo = r.uniform(-90, 90), r.uniform(-180, 180)
        if i % 3 == 0:
            la, lo = np.array([la, 90.0, -90.0, 0.0]), np.array([lo, 180.0, -180.0, 0.0])
        yield call(c.tile_xy, la, lo, z)
        n = r.randrange(1, 9)
        lat = [r.uniform(-88, 88) if i % 7 == 0 else 48 + r.uniform(0, 0.2) for _ in range(n)]
        lon = [((179.9 if i % 2 else 11.0) + r.uniform(0, 0.25) + 180) % 360 - 180 for _ in range(n)]
        yield call(c.cells_for_points, lat, lon, r.choice([0.0, 0.01]), r.choice([0.0, 0.01]), 14, r.choice([4096, 9]))
        yield call(c.cells_for_coords, np.array(lat), np.array(lon), r.choice([179.9, 11.0, -179.95]), 400)
        fr = geodesy.EnuFrame(r.choice([48.1, -88.0, 84.9, 0.0]), r.choice([11.5, 179.99, -180.0]))
        x, y = r.uniform(-9e3, 9e3), r.uniform(-9e3, 9e3)
        yield call(c.cells_for_frame_box, fr, (x, y, x + 3e3, y + 2e3), r.choice([0.0, 200.0]), r.choice([4096, 3]))
    for t in ("14/8/9", "14_8_9", "3/8/1", "1/2", " 2/1/1", "a/b/c", 7, "٣/1/1", "2/1/1/", "-1/0/0", b"1/0/0", "1/+1/0", "1/0_1/0"):
        yield call(c.parse, t)
    for v in (float("nan"), float("inf"), "x", None):
        yield call(c.tile_xy, v, v)
        yield call(c.cells_for_points, [v], [1.0])
    yield call(c.cells_for_points, [], [])
    for bad in ((1, 2), (1.0, 0.0, 0.0), ("a", 0, 0), (25, 0, 0), None):
        yield call(c.check, bad)

    class Md:
        """cells(key, layers, kind) recorded: the order they are asked in, and what is made of the answers."""
        def __init__(self):
            self.asked = []

        def cell(self, key, *a, **k):
            self.asked.append((tuple(key), a, sorted(k.items())))
            return {"land": (tuple(key), "land"), "water": tuple(key), "roads": 7}

        def cells(self, *a, **k):
            self.asked.append((a, sorted(k.items())))
            return self.cell(a[0])

        def layers(self, *a, **k):
            self.asked.append((a, sorted(k.items())))
            return self.cell(a[0])
    for layers in (("land",), ("roads", "water"), None, (), "land"):
        md = Md()
        try:
            got = call(c.load_cells, md, [c.CellKey(14, 5, 6), c.CellKey(14, 6, 6)], layers, "demand")
        finally:
            asked = canon(md.asked)
        yield got
        yield asked


@group
def tilepack():
    import tilepack as t
    r = rnd("tilepack")
    for i in range(60):
        k, z = r.randrange(0, 4), r.randrange(0, 15)
        x, y = r.randrange(1 << z), r.randrange(1 << z)
        (pz, px, py), at = t.pack_of(z, x, y, k)
        yield canon((pz, px, py, at, t.tile_at(z, px, py, k, at), t.path(z, px, py)))
        tiles = {r.randrange(1 << (2 * k)): r.randbytes(r.randrange(0, 40)) for _ in range(r.randrange(0, 6))}
        b = t.build(z, px, py, k, tiles)
        yield canon(b)
        yield call(t.parse, b)
        yield call(t.parse, b[:r.randrange(len(b) + 1)])
        d = bytearray(b)
        d[r.randrange(min(len(d), 60))] ^= 1 << r.randrange(8)
        yield call(t.parse, bytes(d))
        yield call(t.parse, memoryview(b))
        mz = r.randrange(0, 9)
        packs = [(q, r.randrange(1 << max(0, q - k)), r.randrange(1 << max(0, q - k)))
                 for q in (r.randrange(0, mz + 1) for _ in range(9))]
        ix = t.index_build(k, mz, iter(packs))
        yield canon(ix)
        yield call(t.index_check, ix)
        yield call(t.index_check, ix + b"\0" if i % 2 else ix[:-1])
        yield canon([t.index_has(ix, *p) for p in packs] + [t.index_has(ix, q, 0, j) for q in range(-1, 10) for j in (-1, 0, 1, 600)])
        yield call(t.index_build, k, mz, [(mz, 1 << mz, 0)])
        yield call(t.index_build, k, mz, [(mz + 1, 0, 0)])
        yield call(t.index_build, k, mz, [(-1, 0, 0)])
    yield call(t.build, 1, 2, 3, 1, {0: b"a", 9: b"zz", 1: None})
    yield call(t.build, 300, 2, 3, 1, {})
    yield call(t.build, 3, -2, 3, 1, {})
    yield call(t.pack_of, 5, -7, 3, 2)
    yield call(t.pack_of, 5, 7, 3, -1)
    yield call(t.index_has, b"", 1, 2, 3)
    yield call(t.index_check, b"")


@group
def missindex():
    import missindex as m
    r = rnd("missindex")
    for p in ("a/b/12.404", "12.404", "a/404", "a/x.404", "a/.404", "a/1 .404", "a/٣.404", "a/²/7.404", "/7.404",
              "a/7.4040", "a/007.404", "a/b\\7.404", "a/-7.404", ""):
        yield call(m.split, p)
    yield call(m.split, None)
    bits = [b"1 5", b"1 0", b"2 1.5", b" 3\t7 ", b"-1 5", b"4 nan", b"4 1e12", b"5 1_0", b"0_6 9", b"7", b"7 8 9", b"\xff 3",
            b"8 -0.0", b"+9 2e3", b"9 inf", b"10 .5", b"11 0x1", b"", b"12 5\r", b"99999999999999999999999 4"]
    for _ in range(80):
        yield call(m.parse, b"\n".join(r.choice(bits) for _ in range(r.randrange(0, 9))) + r.choice([b"", b"\n", b"\n3 4"]))
    with tempfile.TemporaryDirectory(prefix="rust-replay-") as d:
        def rel(v):
            return json.loads(json.dumps(v).replace(json.dumps(d)[1:-1], "D").replace("\\\\", "/"))
        said, wrote = [], []

        class Disk:
            def wrote(self, *a):
                wrote.append([rel(str(v)) for v in a])
            read = forget = wrote
        m.listeners.append(lambda p, added: said.append((rel(p), added)))
        m.listeners.append(lambda p, added: 1 / 0)
        try:
            for i in range(60):
                col = os.path.join(d, "src%d" % r.randrange(2), "14", str(r.randrange(3)))
                ps = [os.path.join(col, f"{r.randrange(6)}.404") for _ in range(r.randrange(1, 4))]
                do = r.randrange(6)
                if do < 3:
                    yield call(m.record, ps if len(ps) > 1 else ps[0], Disk(), r.choice([1000.0, 2000.6, 1500]))
                elif do == 3:
                    yield call(m.clear, ps[0], Disk())
                elif do == 4:
                    os.makedirs(col, exist_ok=True)
                    with open(ps[0], "w"):
                        pass
                    os.utime(ps[0], (777.0, 777.0))
                    yield call(lambda c: sorted(m.legacy(c)), col).replace(d, "D")      # (a folder lists its files in the disk's order)
                else:
                    yield call(m.migrate, col, Disk())
                yield canon([m.when(p) for p in ps] + [m.known(p) for p in ps])
                yield canon(m.column(col))
                if i == 40:
                    yield call(m.flag_sources, d, ("src1",))
                    yield canon([m.migrated(os.path.join(d, s, "14", "1")) for s in ("src0", "src1")])
            yield call(m.record, os.path.join(d, "404"))
            yield call(m.clear, os.path.join(d, "404"))
            yield canon(sorted((rel(a), sorted(f), [open(os.path.join(a, q), "rb").read() for q in sorted(f)])
                               for a, _, f in os.walk(d)))
            yield canon(said)
            yield canon(wrote)
        finally:
            del m.listeners[-2:]
            m.reset_memo()


def _pb(*fields):
    """Protobuf bytes from (field number, bytes | int | float) pairs."""
    def vi(n):
        out = b""
        n &= (1 << 64) - 1
        while n > 127:
            out += bytes([n & 127 | 128])
            n >>= 7
        return out + bytes([n])
    out = b""
    for f, v in fields:
        if isinstance(v, float):
            out += vi(f << 3 | 1) + struct.pack("<d", v)
        elif isinstance(v, int):
            out += vi(f << 3) + vi(v)
        else:
            out += vi(f << 3 | 2) + vi(len(v)) + v
    return out


@group
def placedetails():
    import mapcells as c
    import placedetails as p
    r = rnd("placedetails")
    text = ["", "  Café\tBar \n", "x" * 700, 5, None, 1.5, True, "[1", "é\x00b\x85c", "https://a.b/c", "HTTP://X.y", "a@b.c",
            "a b@c.d", "https://a b", "\u2028u\ud800", "ſ@k.Å"]
    lists = [json.dumps(["https://a.b", "https://a.b", " HTTPS://c.d/ ", "ftp://e", 7, None]), "[1, 2", "{}", "[]", 9, None,
             ["https://q.w/%d" % i for i in range(20)], json.dumps(["a@b.c", "é@ü.x", "a@b", "a@@b.c"]), "[NaN]", " [1]"]
    for _ in range(120):
        tags = {k: r.choice(text) for k in ("id", "@name", "basic_category", "operating_status") if r.random() < 0.8}
        tags.update({k: r.choice(lists) for k in ("phones", "websites", "socials", "emails") if r.random() < 0.8})
        t = lambda: r.choice(text)      # noqa: E731
        tags["names"] = r.choice([json.dumps({"primary": "Ä b"}), {"primary": t()}, "[]", "[1]", None, "{", {}])
        tags["taxonomy"] = r.choice([{"primary": t(), "hierarchy": [t() for _ in range(9)]}, "[2]", "{}", None,
                                     {"hierarchy": "abc"}])
        tags["brand"] = r.choice([{"names": {"primary": t()}, "wikidata": t()}, {"names": [1]}, "{}", None, "[]"])
        tags["addresses"] = r.choice([[{"freeform": t(), "country": t(), "region": 4}], "[]", [3], None, "{}"])
        tags["sources"] = r.choice([[{"dataset": t(), "license": t()} for _ in range(12)] + [4], [{"resource": "osm"}], "7"])
        tags["confidence"] = r.choice([0.12345, "0.9995", "x", None, float("nan"), "inf", 1, 2.5e-4, 0.0625, True, " 0.5 ",
                                       "1_0", [1]])
        yield call(p.details, tags)
    yield call(p.details, {"brand": "[1]"})
    yield call(p.details, {})
    rows = [{"id": "a", "lat": 1, "lon": "2"}, {"id": "a", "lat": 3, "lon": 2}, {"id": "", "lat": 1, "lon": 2}, 5,
            {"id": 5, "lat": 1, "lon": 1}, {"id": "b", "lat": None, "lon": 1}, {"id": "c", "lat": 86, "lon": 1},
            {"id": "d", "lat": 1, "lon": -180.0}, {"id": "e", "lat": 10 ** 400, "lon": 1}, {"id": "f" * 999, "lat": 1, "lon": 1},
            {"id": "g", "lat": float("nan"), "lon": 1}, {"id": "h", "lat": True, "lon": 1}, {"id": "ü", "lat": " 4 ", "lon": -5}]
    for i in range(60):
        yield call(p.request, {"places": [r.choice(rows if i % 2 else rows[:2] + rows[11:]) for _ in range(r.randrange(1, 4))]})
    for v in ({}, {"places": []}, {"places": rows[:1] * 999}, {"places": (1,)}, {"places": {}}):
        yield call(p.request, v)
    for v in (1, True, None, "1", 2 ** 80, 1.0, -3):
        yield call(p.request_id, {"id": v})
    yield call(p.request_id, {})
    vals = [_pb((1, "wört".encode())), _pb((2, b"\0\0\x80?")), _pb((3, 1.25)), _pb((4, -5)), _pb((5, 9)), _pb((6, 7)), _pb((6, 8)),
            _pb((7, 1)), b"", _pb((1, b"\xff"))]

    def tile(ids):
        keys = [b"id", b"name", b"confidence", b"a\xff"]
        v = vals + [_pb((1, s.encode())) for s in ids]
        feats = []
        for j in range(len(ids)):
            tg = [0, len(vals) + j] + [q for _ in range(3) for q in (r.randrange(1, 4), r.randrange(len(vals)))]
            if r.random() < 0.05:
                tg.append(1)
            if r.random() < 0.03:
                tg += [77, 1]
            feats.append(_pb((1, j), (2, b"".join(bytes([q]) for q in tg)), (3, 1), (4, b"\x09\x02\x02")))
        return _pb(*[(1, p.LAYER.encode())], *[(2, f) for f in feats], *[(3, k) for k in keys], *[(4, x) for x in v], (5, 4096),
                   (15, 2))
    raws = []
    for i in range(80):
        b = _pb((3, _pb((1, b"other"), (2, b"")))) + _pb((3, tile(["p%d" % r.randrange(9) for _ in range(r.randrange(0, 5))])))
        if i % 4 == 1:
            b = b[:r.randrange(len(b))]
        if i % 4 == 2:
            q = bytearray(b)
            q[r.randrange(len(q))] = r.randrange(256)
            b = bytes(q)
        if i % 4 == 3:
            b = gzip.compress(b, mtime=0)
            if i % 8 == 3:
                b = b[:r.randrange(3, len(b))]
        raws.append(b)
        yield call(p.decode_tile, b)
        yield call(p.decode_tile, b, "other")
    rel, asked = ["r1"], []

    def tile_bytes(z, x, y):
        asked.append((z, x, y))
        return None if (x + y) % 5 == 0 else raws[(x * 7 + y) % len(raws)]
    look = p.Lookup(tile_bytes, 3, lambda: rel[0])
    for i in range(60):
        k = c.CellKey(14, 8000 + r.randrange(4), 5000 + r.randrange(3))
        lo0, la0, lo1, la1 = k.bounds()
        want = [("p%d" % r.randrange(9), r.choice([la0, la1, (la0 + la1) / 2]) + r.choice([0, 4e-7, -4e-7]),
                 r.choice([lo0, lo1, (lo0 + lo1) / 2])) for _ in range(3)]
        if i == 30:
            rel[0] = "r2"
        yield call(look.find, want)
        yield canon(asked)
        yield canon(list(look._tiles))
        asked.clear()
    for la, lo in ((0.0, 180.0), (0.0, -180.0), (c.MAX_LAT, 0.0), (-c.MAX_LAT, 0.0), (0.0, 0.0), (48.1, 11.5)):
        o = c.cell_of(la, lo)
        yield canon(sorted(p._near_cells(la, lo, (o.z, o.x, o.y))))


# --- rail, lane and road tags -----------------------------------------------------------------------
@group
def railtags():
    import railtags as t
    r = rnd("railtags")
    sets = [{"gauge": "1435"}, {"b": "1", "a": "2"}, {"a": "2", "b": "1"}, {}, "text", None, 5, {"x": 1}, {"x": 1.0}, {"x": True}, [1]]
    for i in range(50):
        ways = {str(r.randrange(60)): r.choice(sets[:4] if i % 3 else sets) for _ in range(r.randrange(0, 30))}
        if i % 7 == 6:
            ways[r.choice(["x1", "٣", "²", "9" * 25, "007", "7"])] = {"a": "b"}
        w = call(lambda: [getattr(t.Ways(ways), a) for a in ("ids", "idx", "tags")])
        yield w
        o = None if w[0] == "!" else t.Ways.of(ways)
        yield call(lambda: type(t.Ways.of(ways)).__name__)
        if not isinstance(o, t.Ways):
            continue
        keys = [r.choice([str(r.randrange(60)), r.randrange(60), None, "x", "٣", 3.7, "7 ", "0007", True]) for _ in range(12)]
        yield canon([o.row(k) for k in keys])
        yield canon([o.get(k, "no") for k in keys])
        yield call(o.get_many, keys)
        yield canon([len(o), bool(o)])
        rec = np.array([r.choice(["w%d@1" % r.randrange(60), "w%d" % r.randrange(60), "n5@2", "", "r9@1", "w@3", "w٣@1", "w5x",
                                  "w99999999999999999999@1" if i % 9 == 0 else "w3"]) for _ in range(15)])
        import fast
        yield call(o.rows_of, fast.ucs4(rec), rec)
    yield call(t.Ways, {"9" * 25: {}})
    yield call(t.Ways.of, [1])
    for i in range(40):
        lst = lambda: r.choice([[r.randrange(50) for _ in range(r.randrange(0, 8))], [5, -3, 5], [1, True], [1, "2"], "no", [], (1, 2),  # noqa: E731
                                [2 ** 62, 2 ** 62, 2 ** 62] if i % 5 == 0 else [3]])
        rules = {k: r.choice([{v: lst() for v in ("50", "100", "none")}, {7: lst()}, [1], None, {}]) for k in ("maxspeed", "lit", "z")}
        o = t.Rules(rules)
        yield canon(o.keys)
        ids = [r.choice([str(r.randrange(80)), None, "x", "٣", 5]) for _ in range(12)]
        for k in ("maxspeed", "lit", "none"):
            yield call(o.get_many, k, ids)
        yield call(o.get_many, "lit", [])
    yield call(t.Rules, {"a": {"b": [2 ** 70]}})
    yield call(t.Rules, None)
    for i in range(40):
        n = r.randrange(0, 6)
        doc = {"keys": ["w", 5, "t"], "sets": [[r.choice([None, 1, "a", 2.5]) for _ in range(r.randrange(0, 5))] for _ in range(3)],
               "ids": [r.randrange(1, 9) for _ in range(n)], "set": [r.randrange(-1 if i % 6 == 0 else 0, 4 if i % 5 == 0 else 3) for _ in range(n)]}
        if i % 8 == 7:
            doc.pop(r.choice(["keys", "sets", "ids", "set"]))
        x = call(lambda: [getattr(t.XsecTable(doc), a) for a in ("sets", "ids", "set")])
        yield x
        if x[0] != "!":
            yield call(t.XsecTable(doc).get_many, [r.choice([None, str(r.randrange(30)), r.randrange(30)]) for _ in range(9)])
            sh = {"xsec": doc}
            yield call(lambda: t.xsec_table(sh, None) is t.xsec_table(sh, None) is sh["_xsec_obj"])
    yield call(t.xsec_table, {}, None)
    yield call(t.xsec_table, None, None)
    yield call(t.XsecTable, {"ids": ["x"], "set": [0]})


def _tile_table(ot, r, n):
    """A decoded row group (OsmTags._decode's arrays) of n ways round 11.0 E 48.0 N, with raceway lines and geometry."""
    t = {"id": np.array([1000 + r.randrange(50) for _ in range(n)], np.int64), "frn": np.arange(n, dtype=np.int64) + 70,
         "race": np.array([r.random() < 0.3 for _ in range(n)], bool), "bus": np.array([r.random() < 0.15 for _ in range(n)], bool)}
    word = {"osm_oneway": ["yes", "-1", "no"], "lane_hw": ["motorway", "trunk_link"], "osm_highway": ["construction"], "name": ["Straße", "A 9", ""]}
    for c in ot.COLUMNS:
        if c in ot.TEXT_COLUMNS:
            v = [r.choice([None, None] + [s.encode() for s in word.get(c, ["yes", "asphalt"])]) for _ in range(n)]
            t[c + "_ok"] = np.array([s is not None for s in v], bool)
            t[c + "_off"] = np.concatenate([[0], np.cumsum([len(s or b"") for s in v])]).astype(np.int32)
            t[c] = np.frombuffer(b"".join(s or b"" for s in v), np.uint8)
        else:
            t[c] = np.array([r.choice([float("nan"), float(r.randrange(1, 6))]) for _ in range(n)],
                            np.float32 if c in ot.EXACT32 else np.float64)
    x, y = [np.array([o + r.uniform(0, 0.02) for _ in range(n)]) for o in (11.0, 48.0)]
    d = np.array([r.choice([0.001, 0.004]) for _ in range(n)])
    for c, v in (("bx0", x), ("by0", y), ("bx1", x + d), ("by1", y + d)):
        t[c] = v.astype(np.float32)
    lines, geom = [], {}
    for i in range(n):
        k = r.randrange(3, 9)
        a = np.linspace(0, 2 * math.pi, k + 1) if r.random() < 0.6 else np.linspace(0, 4, k + 1)
        s = d[i] * r.choice([0.1, 0.5, 1.0])
        ring = np.column_stack([x[i] + s * np.round(np.cos(a), 6), y[i] + s * np.round(np.sin(a), 6)])
        lines.append((70 + i, int(t["id"][i]), {"name": "n%d" % i, "width": "7"}, ring))
        if r.random() < 0.8:
            geom[70 + i] = ring
    t["lines"], t["geom"] = lines, geom
    t["inside"] = {70 + i: [70 + r.randrange(n) for _ in range(r.randrange(0, 4))] for i in range(n)}
    return t


@group
def osmtags():
    import mapgeom as mg
    import osmtags as ot
    r = rnd("osmtags")
    for v in ("w1360453999@2", "w12", "w", "n5", "", None, "w٣", "w5é", "w" + "9" * 30, "w007@1", "W5", "w1\n", "w12٣"):
        yield call(ot.way_id, v)
    yield call(ot.way_id, 5)
    for i in range(40):
        g = {r.randrange(99): {"bbox": {k: [r.uniform(-3, 3), r.uniform(-3, 3)] for k in ("xmin", "xmax", "ymin", "ymax")}} for _ in range(6)}
        for q in g.values():
            if r.random() < 0.3:
                q["bbox"] = r.choice([None, {}, {"xmin": ["x"]}, {"ymax": [1.0, float("nan")]}, {"xmax": [0, "2"]}])
        yield call(ot.OsmTags._candidates, g, (r.uniform(-3, 0), r.uniform(-3, 0), r.uniform(0, 3), r.uniform(0, 3)))
    yield call(ot.OsmTags._candidates, {1: {}}, (0, 0, 1))
    for i in range(45):
        t = _tile_table(ot, r, r.randrange(1, 14))
        if i % 6 == 5:
            for k in ("osm_bridge", "osm_bridge_ok", "osm_bridge_off"):
                t.pop(k)
        x, y = 11.0 + r.uniform(0, 0.01), 48.0 + r.uniform(0, 0.01)
        b = (x, y, x + r.choice([0.0, 0.004, 0.02]), y + 0.01)
        if i % 5 == 0:
            b = (float(t["bx1"][0]), float(t["by1"][0]), 12.0, 49.0)
        keys = sorted(t)
        yield call(ot.cell_rows, t, b)
        rows = ot.cell_rows(t, b)
        yield canon([ot._maybe_outline(q) for q in rows])
        yield call(ot.from_tile, t, b)
        need = [(x + 0.002, y + 0.002, x + 0.003, y + 0.003), (11.0, 48.0, 11.0001, 48.0001)]
        for q in (None, [], need):
            yield call(ot._lane_rows, rows, q)
            yield call(ot.geometry_from_tile, t, b, q)
        yield canon(keys == sorted(t))
        rings = [q[3] for q in t["lines"]]
        yield canon([ot.is_outline(q, rings[:j] + rings[j + 1:]) for j, q in enumerate(rings)])
        yield canon([ot._seg_dist(rings[0], q) for q in rings] + [ot._seg_dist(rings[0], rings[0][:1])])
    yield call(ot.cell_rows, None, (0, 0, 1, 1))
    yield call(ot.from_tile, None, (0, 0, 1, 1))
    yield call(ot.geometry_from_tile, None, (0, 0, 1, 1))
    yield call(ot.is_outline, [], [])
    yield call(ot.is_outline, [[0, 0], [1, 0], [1, 1], [0, 0]], [[]])
    yield call(ot._seg_dist, np.zeros((0, 2)), np.zeros((3, 2)))

    def feats(f):
        return [f.layer, f.ids, f.kind, f.part_off, f.ring_off, f.coord_off, f.lonlat, f.attrs, f.rules]
    val = {"bridge": ["yes", "no", None, "", 5], "tunnel": ["yes", None, "no"], "layer": ["1", "x", None, 0, -2.5, "nan"],
           "surface": ["Asphalt", "gravel", None, "PAVED"], "width": ["7.5 m", "x", None, " 12", 9, "3.", "-4"], "oneway": ["yes", "-1", "no", None, "TRUE", 1],
           "lanes": ["2", None, "x", 3], "name": ["Ring", None, "Ä"], "junk": [1]}
    for i in range(50):
        ways = []
        for _ in range(r.randrange(0, 5)):
            k = r.randrange(1, 5)
            c = [[r.uniform(-180, 180), r.uniform(-80, 80)] for _ in range(k)]
            w = {"id": r.choice([r.randrange(40), str(r.randrange(40)), 2 ** 50]), "coords": np.array(c) if i % 2 else c}
            w.update({q: r.choice(v) for q, v in val.items() if r.random() < 0.7})
            ways.append(w)
        yield call(lambda: feats(ot.raceway_features(ways)))
        yield call(lambda: feats(ot.busway_features(ways)))
    yield call(ot.raceway_features, [{"id": "x", "coords": [[0, 0]]}])
    yield call(ot.raceway_features, [{"id": 1, "coords": []}])
    yield call(ot.raceway_features, [{"id": 1}])
    ln = struct.pack("<BII", 1, 2, 3) + struct.pack("<6d", 1.5, 2, 3, 4, float("nan"), 6)
    big = struct.pack(">BII", 0, 2, 2) + struct.pack(">4d", 1.5, 2, 3, 4)
    for b in (ln, big, ln[:-1], ln[:6], b"", None, ln + b"xx", b"\1" + struct.pack("<II", 1, 1) + b"\0" * 16, bytearray(ln), memoryview(ln),
              struct.pack("<BII", 1, 1002, 1) + b"\0" * 24, struct.pack("<BII", 1, 2, 0)):
        yield call(ot._linestring, b)
    old = os.environ.get("BNE_STANDALONE_PATHS")
    try:
        for i in range(60):
            os.environ["BNE_STANDALONE_PATHS"] = "on" if i % 3 else "off"
            n = r.randrange(1, 9)
            off = np.arange(n + 1, dtype=np.int64)
            ll = np.array([[11.0 + r.uniform(0, 0.01), 48.0 + r.uniform(0, 0.01)] for _ in range(2 * n)], np.float64)
            f = mg.Features("roads", np.array(["s%02d" % j for j in range(n)]), np.full(n, mg.LINE, np.uint8), off, off, off * 2, ll)
            cls = [r.choice(["residential", "footway", "path", "motorway", "cycleway"]) for _ in range(n)]
            f.attrs = {"class": mg.text_column(cls), "name": mg.text_column([r.choice(["A", "B", None]) for _ in range(n)]),
                       "src_record": mg.text_column([r.choice(["w%d@1" % r.randrange(9), "r5@1", None]) for _ in range(n)]),
                       "subtype": mg.text_column(["road"] * n), "subclass": mg.text_column([None] * n)}
            if i % 4 != 1:
                f.rules["src_ways"] = mg.rule_table([(r.randrange(n), r.choice(["w%d@2" % r.randrange(12), "r1", ""]),
                                                      r.choice([None, (0.25, 0.5), (0.1, 0.9)])) for _ in range(r.randrange(0, 5))])
            tags = {j: {k: r.choice(v) for k, v in (("lit", ["yes", "no"]), ("name", ["A", "B"]), ("osm_oneway", ["yes", "no"]),
                                                    ("lanes", [2, 4]), ("width", [7.5]), ("osm_surface", ["gravel"])) if r.random() < 0.6}
                    for j in range(9)}
            yield call(lambda: feats(ot.join(f, tags, (lambda *a, **k: {}) if i % 2 else None)))
    finally:
        os.environ.pop("BNE_STANDALONE_PATHS", None)
        if old is not None:
            os.environ["BNE_STANDALONE_PATHS"] = old


# --- wind turbines, world props ----------------------------------------------------------------------
@group
def windturbines():
    import geodesy
    import windturbines as w
    r = rnd("windturbines")
    for v in ("12", " 12.5 M", "40 ft", "40'", "12 Metres", "12metre", "0", "-3", "1e3", "x", None, 7, 7.5, True, "٣", "12.", ".5", "5 m\n",
              "9" * 400, "3 fT ", "12 K", "12\u00a0m", b"12", float("nan"), "00012.50 feet"):
        yield call(w.length_m, v)
        tg = {"height:hub": v, "rotor:diameter": r.choice(["80", None, v]), "height": "150"}
        yield call(w.dimensions, tg)
        yield canon([w.small(tg), w.sized(tg), w.sized({"height": v}), w.small({"rotor:diameter": v})])
    yield call(w.dimensions, {})
    base = {"power": "generator", "generator:source": "wind"}
    extra = [{}, {"disused": "yes"}, {"generator:source": ""}, {"generator:method": "wind_turbine", "generator:source": ""}, {"power": "plant"},
             {"abandoned:power": "x"}, {"end_date": "2020"}, {"site": "wind_farm"}, {"generator:type": "windfarm"}, {"type": "site"}, {"demolished": 1},
             {"generator:status": "decommissioned"}, {"height:hub": "90"}, {"construction": "TRUE"}, {"generator:source": "solar"}]
    for e in extra:
        yield canon(w._active_tags({**base, **e}))
    yield call(w._active_tags, None)

    def ring(la, lo, m, k, twist=False, close=True):
        a = [2 * math.pi * j / k for j in range(k)]
        if twist:
            a[1], a[2] = a[2], a[1]
        p = [{"lat": la + round(m * math.sin(q), 5) / 110540, "lon": lo + round(m * math.cos(q), 5) / 111320} for q in a]
        return p + p[:1] if close else p
    lat0 = 50.0
    for i in range(120):
        els = []
        for _ in range(r.randrange(1, 9)):
            la, lo = lat0 + r.randrange(6) * 0.00004, r.choice([8.0, 8.0, 179.99999, -180.0, 180.0]) + r.randrange(3) * 0.00001
            tags = {**base, **(r.choice(extra) if r.random() < 0.3 else {})}
            e = {"type": "node", "id": r.randrange(1, 12), "lat": la, "lon": min(lo, 180.0), "tags": tags, "version": r.choice([1, 2, "3"])}
            if r.random() < 0.5:
                e = {"type": "way", "id": r.randrange(1, 12), "tags": tags, "version": r.randrange(4), "nodes": [r.randrange(30) for _ in range(4)],
                     "geometry": ring(la, lo, r.choice([3, 8, 60, 0.00001]), r.randrange(3, 9), r.random() < 0.15, r.random() < 0.9)}
            if r.random() < 0.12:
                e[r.choice(list(e))] = r.choice([None, "x", -1, [], float("nan"), 1e400, "7"])
            if r.random() < 0.05:
                e.pop(r.choice(list(e)))
            els.append(e)
        yield call(w.features_from_document, {"elements": els})
        yield canon([w.is_wind_turbine(e) for e in els])
        yield canon([w._way_ring(e) for e in els])
    for v in (None, {}, {"elements": [5, None]}, {"elements": None}, []):
        yield call(w.features_from_document, v)
    with open(w.DATA_PATH, "rb") as f:
        yield call(w.selected_from_document, json.loads(f.read()))
    yield canon(w._load())
    idx = w._index()
    yield canon({k: v for k, v in idx.items()})
    n = len(idx["lat"])
    for i in range(60):
        k = r.randrange(n)
        la, lo, d = float(idx["lat"][k]), float(idx["lon"][k]), r.choice([0.0, 0.01, 0.2])
        yield call(w.near, la - d, lo - d, la + d, lo + d)
    yield call(w.near, -85, 179.0, 85, -179.0)
    yield call(w.near, -20, -180, 60, -170)
    yield call(w.near, 60.0, 1.0, 50.0, 2.0)
    yield call(w.near, "x", 1.0, 50.0, 2.0)

    import revisit
    faults = []
    old, revisit.fault = revisit.fault, lambda *a, **k: faults.append(a)
    try:
        T = [w.Turbine("osm:node:%d" % i, 50.0 + i * 0.001, 8.0, r.choice([{}, {"height:hub": "90"}, {"rotor:diameter": "5"}, {"height": "30 ft"}]), i)
             for i in range(25)]
        fr = geodesy.EnuFrame(50.0, 8.0)
        for f in (None, lambda la, lo: True, lambda la, lo: la > 50.01, lambda la, lo: 1 / 0, lambda la, lo: None):
            yield call(w.keep, T, f)
        for el in (lambda la, lo: la * 2, lambda la, lo: 7, lambda la, lo: np.where(la > 50.01, np.nan, 3.0), lambda la, lo: 1 / 0, lambda la, lo: [1, 2]):
            yield call(w.rows_for_features, fr, T, el, r.choice([True, False, 1]))
            yield canon(len(faults))
        yield call(w.rows_for_features, fr, [], None)
        for i in range(40):
            k = r.randrange(n)
            la, lo = float(idx["lat"][k]), float(idx["lon"][k])
            fr = geodesy.EnuFrame(la + r.uniform(-0.01, 0.01), lo + r.uniform(-0.01, 0.01))
            yield call(w.tile_turbines, fr, r.randrange(-1, 2), r.randrange(-1, 2), lambda a, b: a * 0 + 5.5)

        class Lc:
            def __init__(self, v):
                self.v = v

            def sample(self, lon, lat):
                return np.where(np.floor(lat * 3000).astype(int) % 2 == 0, self.v, 10)

        class Md:
            def cell(self, key, layers, kind):
                v = {0: 50, 1: 50, 2: 50, 3: None}[key.y % 4]
                asked.append((tuple(key), layers, kind))
                return dataclasses.make_dataclass("C", ["layers"])({"landcover": Lc(v)} if v else {})
        asked = []
        built = w.worldcover_built_fn(Md())
        for i in range(40):
            yield call(built, r.uniform(-84, 84), r.uniform(-179, 179))
        yield canon(asked)
    finally:
        revisit.fault = old


@group
def worldprops():
    import geodesy
    import mapgeom as mg
    import worldprops as p
    r = rnd("worldprops")
    hs = ["3", "3 m", "9m", "x", "", None, 6.0, "6.0", "nan", "-1", "inf", "٣", "1_0", 0, " 5 "]
    for h in hs:
        for m in ("bollard", " Pedestrian ", "ped", "pole", "", None, 5):
            for g in ("streetlight", "other"):
                tg = {"height": h, "lamp_mount": m}
                yield call(p.pedestrian_lamp, tg, None, 1.0, 2.0, g)
        yield call(p.pedestrian_lamp, {"height": h, "lamp_mount": "ped"}, lambda: [], 1.0, 2.0, "x")
    tagv = [None, float("nan"), {"height": "12"}, '{"height": "7.5 m"}', '{"advertising": "Billboard "}', '{" Advertising": "billboard"}', "[1]", "{", "", " nan ",
            '{"height": 1e400}', '{"a": {"b": [1, 2.50, "é"]}}', 7]

    def layer(kinds, name="infrastructure", ids=None, at=0):
        ll, coord, ringo, parto = [], [0], [0], [0]
        for j, k in enumerate(kinds):
            la, lo = 48.0 + r.uniform(0, 0.02), 11.0 + r.uniform(0, 0.02)
            c = [[lo, la]] if k == mg.POINT else [[lo + r.uniform(0, 0.004), la + r.uniform(0, 0.004)] for _ in range(r.randrange(1, 7))]
            if k == mg.POLYGON:
                c = c + c[:1]
            ll += c
            coord.append(len(ll))
            ringo.append(j + 1)
            parto.append(j + 1)
        n = len(kinds)
        f = mg.Features(name, np.array(ids if ids is not None else ["i%03d" % (at + j) for j in range(n)] or ["x"])[:n], np.array(kinds, np.uint8), np.array(parto, np.int64),
                        np.array(ringo, np.int64), np.array(coord, np.int64), np.array(ll, np.float64).reshape(-1, 2))
        f.attrs = {"tags": np.array([r.choice(tagv) for _ in range(n)] + [None], object)[:n], "height": np.array([r.choice([float("nan"), 5.0, 90.0]) for _ in range(n)])}
        return f
    fr = [geodesy.EnuFrame(48.01, 11.01), geodesy.EnuFrame(48.0, 11.0, 300.0), geodesy.EnuFrame(48.02, 11.0)]
    for i in range(40):
        f = layer([r.choice([mg.POINT, mg.LINE, mg.POLYGON]) for _ in range(r.randrange(0, 9))])
        n = len(f.kind)
        if i % 9 == 8:
            f.attrs.pop("tags")
        if i % 9 == 7:
            f.attrs["height"] = ["x", None, 3][:n]
        for _ in range(2):
            yield canon([p._tags_of(f, j) for j in range(n + 1)])
            yield canon([p._tags_of(f, np.int64(j)) for j in range(n)])
        yield canon([p.water_scale(f, j) for j in range(n + 1)])
        yield call(p._board_rows, f)
        for g in fr + [fr[0]]:
            yield canon([p._ring_xy(f, j, g) for j in range(n)])
            yield call(p._centres, g, f, range(n), r.choice([1, 3]))
            lines, at = p._layer_lines(g, f)
            yield canon([lines, at])
            rows = r.choice([None, np.array(sorted(r.sample(range(n), n // 2)), np.int64)])
            yield canon(p._picked(f, rows, at))
            lines = p._polylines(g, [(f, rows), (f, None)])
            yield canon(lines)
            yield canon([len(v) if isinstance(v, dict) else 0 for v in f.__dict__["_wp_memo"].values()])
            pts = np.array([[r.uniform(-900, 900), r.uniform(-900, 900)] for _ in range(r.randrange(0, 7))]).reshape(-1, 2)
            for d in (5.0, 90.0, 700):
                yield call(p._near_roads, pts, lines, d)
            for q in pts:
                yield call(p._road_delta, q, lines, r.choice([80.0, 2000]))
        yield call(p._memo, f, "one", None, lambda: 5)
        yield call(p._memo, f, "one", None, lambda: 6)
        yield call(p._memo, f, "none", None, lambda: None)
        xy = np.array([[r.uniform(-50, 50), r.uniform(-50, 50)] for _ in range(r.randrange(1, 8))])
        yield canon([p._area(xy), p._centre(xy), p._inside(xy[0, 0], xy[0, 1], (-20, -20, 20, 20)), p._inside(-20, 20, (-20, -20, 20, 20))])
        yield call(p._local_offset, r.uniform(-400, 400), r.uniform(-9, 9), r.uniform(-9, 9))
        yield call(p._ll, fr[i % 3], r.uniform(-9e3, 9e3), r.uniform(-9e3, 9e3))
    yield call(p._near_roads, np.zeros((2, 2)), [np.zeros((3, 2)), np.zeros((1, 2))], 1.0)
    yield call(p._road_delta, np.zeros(2), [np.zeros((3, 2))], 1.0)
    yield call(p._centre, np.zeros((0, 2)))
    for tg in ({"advertising": "billboard"}, {5: 6, " ADVERTISING ": " BILLBOARD"}, {"advertising": None}, {}, {"advertising": "column"}):
        yield call(p._advertising, tg)
    yield call(p._advertising, None)
    P = mg.POINT
    a, b, c, e = layer([P] * 5), layer([P] * 5, at=3), layer([P] * 4, ids=["i001", "i002", "i003", "i004"]), layer([])
    d = layer([P] * 3)
    d.ids = None
    ob = dataclasses.make_dataclass("Other", ["kind", "ids"])
    x, y = ob(np.zeros(3, np.uint8), np.array(["i001", "q1", "q2"])), ob(np.zeros(2, np.uint8), np.array(["q1", 7], object))
    seen = {1: a, 2: b, 3: c, 4: e, 5: d, 6: None, 7: x, 8: y}

    class Md:
        def cell(self, key, layers, kind):
            if key == 9:
                raise OSError("down")
            return dataclasses.make_dataclass("C", ["layers"])({layers[0]: seen[key]})
    names = {id(v): k for k, v in seen.items()}
    for i in range(60):
        ks = [r.randrange(1, 10) for _ in range(r.randrange(0, 7))]
        yield call(lambda: [(names[id(f)], rows) for f, rows in p._layer(Md(), ks, "infrastructure")])


# --- the download cache, the CDN's switches, dataset manifests, the companion feed ---------------------
@group
def cache():
    import cache as c
    r = rnd("cache")
    for v in (0, 1, 2.5, "3", -1, 1e9, float("nan"), "x", None, c.MAX_CAP_GB, True, 1e-10):
        yield call(c.cap_bytes, v)
    dirs = list(c.MANAGED)[:3] + list(c.KEPT)[:1] + list(c.MIRRORED)[:1] + ["nope"]
    with tempfile.TemporaryDirectory(prefix="rust-replay-") as d:
        os.makedirs(os.path.join(d, "c"))
        root = os.path.join(d, "c")

        def new():
            k = c.Cache(root, 1.0) if made is None else made()
            k.now = lambda: now[0]
            k._last_save = 0.0
            k.on_change = lambda key, there: said.append((key, there))
            return k
        made, now, said = None, [2000.5], []
        k = new()

        def state():
            return canon([list(k._entries.items()), k._used, k._dirty, said, k.usage(), k.sizes()])
        keys = [f"{q}/14/{j}/{j + 1}.png" for q in dirs for j in range(3)] + [dirs[0] + "/a.tmp", dirs[0] + "/a.tmp.npz", dirs[0]]
        paths = [os.path.join(root, *q.split("/")) for q in keys] + ["/etc/x", root, os.path.join(root, "..", "c", dirs[0], "z.bin"),
                                                                     root + "2/" + dirs[0] + "/a", os.path.join(root, dirs[0], "ü\t.png")]
        yield canon([k._key(q) for q in paths])
        yield canon([k._path(q).replace(d, "D") for q in keys])
        for i in range(150):
            q = r.choice(paths[:18])
            now[0] += r.choice([0.0, 1.25, 60.0])
            do = r.randrange(8)
            if do == 0:
                k.used(q)
            elif do == 1:
                k.used(q, r.randrange(5000))
            elif do == 2:
                k.wrote(q, r.randrange(5000))
            elif do == 3:
                yield call(k.wrote, q)
            elif do == 4:
                k.forget(q)
            elif do == 5:
                yield call(k.read, q)
            elif do == 6:
                os.makedirs(os.path.dirname(q), exist_ok=True)
                with open(q, "wb") as f:
                    f.write(b"x" * r.randrange(1, 300))
                yield call(k.read, q)
            else:
                yield canon(k.sizes([r.choice(keys) for _ in range(4)] + ["no"]))
            yield state()
        for v in (1.0, 2, 0, "4", "x", -1):
            yield call(k.set_cap, v)
            yield canon([k.cap, k._dirty, k._last_save])
        yield call(k.message)
        yield call(k.message, 5.7)
        k.pinned_bytes = 9.9
        yield call(k.message, 0)
        yield call(k.save)
        yield call(k.save)
        ix = os.path.join(root, c.INDEX_FILE)
        with open(ix, "rb") as f:
            whole = f.read()
        yield canon(whole)
        head = c.INDEX_HEADER.encode()
        ok = f"{dirs[0]}/1/2/3.png".encode()
        for body in (whole, whole.replace(b"\n", b"\r\n"), b"", b"junk\n", head, head + b"\tcap=5\tcap=x\n", head + b"\tcap=" + b"9" * 400 + b"\n", head + b"\tcap=-4",
                     head + b"\tx\tcap=1073741824\n5\t6\t" + ok + b"\n1e3\t7\t" + ok + b"x\nnan\t7\t" + ok + b"y\n5\t-1\t" + ok + b"\n5\t6\n5\t6.5\tq\n9\t9\tnope/a\n"
                     + b"5\t6\t" + dirs[0].encode() + b"//a\n5\t6\t" + dirs[0].encode() + b"/../a\n 7 \t 1_0 \t" + ok + b"\tz\n5\t6\t" + dirs[0].encode()
                     + b"/\xff.png\n99999999999\t5\t" + ok + b"q\n\n5\t99999999999999999999999\t" + ok + b"big\n5\t3\t" + dirs[0].encode() + b"/a.tmp\n"):
            with open(ix, "wb") as f:
                f.write(body)
            k = new()
            k._entries.clear()
            k.started = 5000.0
            yield call(k._load_index)
            yield canon([list(k._entries.items()), k._used, k._dirty])
        os.remove(ix)
        k._entries.clear()
        yield call(k._load_index)


@group
def cdn():
    import cdn as c
    import netfetch
    import overturepick
    r = rnd("cdn")
    keep_env = dict(os.environ)
    body = [b""]
    urls = []

    class F:
        def get(self, url, kind="demand", max_bytes=None, **k):
            urls.append((kind, max_bytes))
            if isinstance(body[0], Exception):
                raise body[0]
            return dataclasses.make_dataclass("R", ["body"])(body[0])
    odd = [None, "x", 5, [], {}, True]
    docs = []
    for _ in range(70):
        def on(**k):
            e = {"enabled": r.choice([True, True, True, False, 1, "yes", None])}
            for q, v in k.items():
                if r.random() < 0.8:
                    e[q] = r.choice(v)
            return e if r.random() < 0.9 else r.choice(odd)
        docs.append({"imagery": r.choice([{"bngs2": on(max_zoom=[14, 13, 15, "14"], max_lat=[60, {"14": 55.5}, {"x": 1}, True, None, {"13": "7"}], fine=[True, False, None]),
                                           c.AER: on(request=[False, True])}, None, {}]),
                     "dem": r.choice([{"bngmt": on(release=["2026-11-01", " 2026-11-01 ", "../x", 5, None, "", "v1"])}, None, {"bngmt": None}]),
                     "decisions": on(request=[True, False, 1]), "lidarz": on(), "snowpack": on(version=["2026", 5, "", None]),
                     "bnwt": on(release=["2026-12-16.0", "a/b", " a", "..", None, "2026-11-18.0"]),
                     "cip": on(release=["2026-12-16.0", "2026-11-18.0"], build=["abc1", "a-b", None, "", 5]), "radar_clouds": on()})
    try:
        for i, doc in enumerate(docs + [{}, None, [1], "x"]):
            with tempfile.TemporaryDirectory(prefix="rust-replay-") as d:
                for q in ("BNGE_AERIAL", "BNGE_S2_FINE", "BNGE_DECISIONS_REQUEST", "BNGE_AERIAL_REQUEST_URL"):
                    os.environ.pop(q, None)
                if i % 5 == 1:
                    os.environ["BNGE_AERIAL"] = r.choice(["on", " OFF ", "x"])
                if i % 7 == 1:
                    os.environ["BNGE_S2_FINE"] = r.choice(["0", "1", "x"])
                c._refresh["backoff"].ok()
                body[0] = json.dumps(doc).encode()
                if i % 9 == 8:
                    body[0] = r.choice([OSError("down"), b"{", netfetch.RequestCancelled("x", "http://a/b", "a") if False else ValueError("v"), b" " * (overturepick.SWITCH_MAX_BYTES + 5)])
                yield call(c.switch, F(), d)
                p = os.path.join(d, "cdn", "cdn.json")
                yield canon(os.path.exists(p))
                if i % 4 == 3 and os.path.exists(p):    # an old copy, and the net fails
                    os.utime(p, (1000, 1000))
                    body[0] = OSError("down")
                    yield call(c.switch, F(), d)
                    yield call(c.switch, F(), d)
                    c._refresh["backoff"].ok()
                    os.utime(p)
                yield call(c.clouds_on, d)
                for names in (("naip", "usgs", "eox"), ("eox", "bngs2", "bngs2fine"), ["usgs"], ()):
                    yield call(c.chain, names, F(), d)
                yield call(c.dem_release, F(), d)
                yield call(c.decisions_on, F(), d)
                yield canon([os.environ.get("BNGE_DECISIONS_REQUEST"), os.environ.get("BNGE_AERIAL_REQUEST_URL")])
                yield call(c.lidarz_on, F(), d)
                yield call(c.snowpack_version, F(), d)
                for rel in ("2026-12-16.0", "2026-11-18.0", None):
                    yield call(c.bnwt_base, F(), d, rel)
                    yield call(c.cip_build, F(), d, rel)
                yield canon(urls)
                urls.clear()
        for v in ({}, {"max_lat": 5}, {"max_lat": 5.5}, {"max_lat": True}, {"max_lat": {"3": 4, 5: "6"}}, {"max_lat": {"3": None}}, {"max_lat": "7"}, {"max_lat": float("nan")}):
            yield call(c._max_lat, v, 14)
            yield call(c._max_lat, v, "13")
        for v in ("a", "", " a", "a/b", "a..b", None, 5, "ä", "a\u2003"):
            yield call(c._word_ok, v)
        yield call(c.clouds_on, None)
        yield call(c.clouds_on, "")
    finally:
        os.environ.clear()
        os.environ.update(keep_env)
        c._refresh["backoff"].ok()


@group
def pagesdata():
    import types

    import netfetch
    import pagesdata as p
    import revisit
    r = rnd("pagesdata")
    for v in ({"data": "https://a.b/"}, {"data": "http://a"}, {"data": "https://"}, {"data": 5}, {}, None, [], {"data": "https://a//"}, {"data": "https:///"}):
        yield call(p.data_url, v)
    for v in ({"built": 5}, {}, None, [1], {"built": None}):
        yield call(p.build_of, v)
    now = [1.7e9]
    old = p.time, revisit.fault, os.environ.get(p.SESSION_ENV)
    faults, calls, site = [], [], {}
    revisit.fault = lambda *a, **k: faults.append(1)
    p.time = types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], sleep=lambda s: None, time_ns=lambda: int(now[0] * 1e9))
    errs = [netfetch.NotFound, netfetch.Deferred, netfetch.Offline, OSError]

    class F:
        def get(self, url, kind="demand", **k):
            calls.append((url, kind))
            a = site.get(url, OSError)
            if isinstance(a, type):
                raise a(f"no: {url}", url, "h") if issubclass(a, netfetch.FetchError) else a(f"no: {url}")
            return types.SimpleNamespace(body=a[0], headers=a[1])

    def lm(k):
        return {"last-modified": ["Wed, 23 Dec 2026 10:00:00 GMT", "Wed, 23 Dec 2026 10:00:30 GMT", "Thu, 24 Dec 2026 10:00:00 GMT", "junk", None][k]}

    def wait(m):
        for _ in range(2000):
            if m.fetching is None:
                return
            time.sleep(0.002)
    try:
        for i in range(90):
            with tempfile.TemporaryDirectory(prefix="rust-replay-") as d:
                os.environ.pop(p.SESSION_ENV, None)
                p._PROC.clear()
                p._PINNED.clear()
                p._OWNER[:] = []
                base = "https://pages/x"
                site.clear()
                man = {"built": "b%d" % r.randrange(2), **({"data": "https://host/x/"} if r.random() < 0.6 else {})}
                mans = [json.dumps(man).encode(), b"{", b"[1]", b"\xff", json.dumps({"built": None}).encode()]
                site[base + "/manifest.json"] = r.choice(errs + [(mans[0], lm(r.randrange(5)))] * 6 + [(r.choice(mans), {})])
                for h in (base, "https://host/x"):
                    for f in ("a.bin", "b.bin"):
                        site[f"{h}/{f}"] = r.choice(errs + [(h.encode() + f.encode(), lm(r.randrange(5)))] * 4 + [(b"", None)])
                yield canon([call(p.fetch_data, F(), q, base, "a.bin") for q in (None, "https://host/x")])
                if i % 3 == 0:
                    yield canon(p.start_session(d).startswith(d))
                    yield canon([p.session_owner(d), p.session_owner(d + "x"), p.ensure_session(d) == p.session_dir(d), p.session_pinned(d)])
                if i % 9 == 3:
                    yield call(lambda: p.seed_session(d, {f"x|{base}": r.choice([None, mans[0].decode()]), "y|z": "{}"}).startswith(d))
                    yield call(p.session_entries, d)
                changed = []
                m = p.Manifest(d if i % 8 else None, F(), "x", base=base, ttl=100, retry_s=10, wait_s=20, on_change=lambda: changed.append(m.built))
                m.any_build = i % 11 == 10
                if i % 5 == 4 and m.dir:
                    os.makedirs(m.dir)
                    with open(os.path.join(m.dir, "manifest.json"), "wb") as f:
                        f.write(json.dumps({"built": "pin"}).encode() if i % 2 else b"{")
                    os.utime(os.path.join(m.dir, "manifest.json"), (now[0] - r.choice([5, 500]),) * 2)

                def look():
                    wait(m)
                    t = m.refresh_at
                    return canon([m.manifest, m.built, m.data, m.decided, m.mine, None if t is None else round(t - now[0], 3), m.missing, changed, len(faults), calls])
                yield canon(m.ident())
                yield call(m.known)
                yield call(m.known, 5)
                yield look()
                for step in range(3):
                    yield call(m.current)
                    yield look()
                    for f in ("a.bin", "b.bin"):
                        yield call(m.fetch, f, r.choice(["demand", "prefetch"]))
                    yield look()
                    now[0] += r.choice([1, 70, 400])
                    if r.random() < 0.4:
                        site[base + "/manifest.json"] = (json.dumps({"built": "new"}).encode(), lm(0))
                yield call(m.build)
                yield look()
                yield canon([call(p.session_get, d, m.ident()), sorted(p.session_entries(d).items())])
                yield call(p.session_put, d, m.ident(), "other", "t")
                yield call(p.session_take, d, "new|1", lambda: "{}", "t")
                yield call(p.session_take, d, "new|1", lambda: 1 / 0, "t")
                yield canon([os.path.basename(p._entry(d, q)) for q in ("ä b/c|x", "x" * 60, "|", "a.b-c_d|e")])
                loc = os.path.join(d, "loc")
                os.makedirs(loc)
                k = p.Manifest(d, F(), "loc", local=lambda: loc)
                yield call(k.current)
                with open(os.path.join(loc, "manifest.json"), "w") as f:
                    json.dump({"built": 3}, f)
                yield call(k.current)
                yield canon([k.built, k.decided])
                yield canon([q for _, _, names in os.walk(d) for q in names if ".part" in q])
                calls.clear()
                now[0] += 1000
        with tempfile.TemporaryDirectory(prefix="rust-replay-") as d:
            q = os.path.join(d, "f")
            yield call(p.write_atomic, q, b"abc")
            yield call(p.write_atomic, os.path.join(d, "no", "f"), b"abc")
            yield call(p.write_atomic, q, "text")
            yield canon([open(q, "rb").read(), os.listdir(d)])
    finally:
        p.time, revisit.fault = old[:2]
        os.environ.pop(p.SESSION_ENV, None)
        if old[2] is not None:
            os.environ[p.SESSION_ENV] = old[2]
        p._PROC.clear()
        p._PINNED.clear()
        p._OWNER[:] = []


@group
def companionfeed():
    import companionfeed as c
    r = rnd("companionfeed")
    t = [100.0]
    f = c.Feed("1.2", ("https://a.b",), "local", clock=lambda: t[0])
    f.port = 4711
    odd = [None, 0, 1.5, "2", "x", float("nan"), -0.0, True, 3]
    q = asyncio.Queue()
    f._streams.add(q)
    for i in range(150):
        a = [r.choice([r.uniform(-95, 95), 48.1, "11", None, float("nan"), "x"]) if i % 3 == 0 else r.uniform(-90, 90), r.uniform(-185, 185)]
        v = [r.choice(odd) if i % 4 == 0 else r.uniform(-9, 9) for _ in range(3)]
        t[0] += 0.125
        yield call(f.publish, *a, *v, r.choice([5, None, "a", True, 2.0]))
        yield canon([f.pose, q.qsize()])
        if i % 11 == 0:
            while q.qsize():
                q.get_nowait()
    for h in (None, "", "127.0.0.1:4711", " LocalHost:4711 ", "localhost", "evil:4711", "127.0.0.1:4712", "[::1]:4711"):
        yield call(f._host_ok, h)
        yield call(c.Feed("1", (), "lan")._host_ok, h)
    for o in ("https://a.b", "https://A.b", "", None):
        yield call(f._headers, "200 OK", "text/plain", o, "X: 1\r\n")

    class W:
        def __init__(self):
            self.b, self.closed = b"", 0

        def write(self, b):
            self.b += b

        async def drain(self):
            pass

        def close(self):
            self.closed += 1

    async def ask(raw, eof=True, feed=f):
        rd, w = asyncio.StreamReader(limit=2 ** 14), W()
        rd.feed_data(raw)
        if eof:
            rd.feed_eof()
        await asyncio.wait_for(feed.handle(rd, w), 20)
        return [w.b, w.closed, len(feed._streams)]
    f._streams.clear()
    host = b"Host: 127.0.0.1:4711\r\n"
    for raw in (b"GET /v1/info HTTP/1.1\r\n" + host, b"GET /v1/pose?x=1 HTTP/1.1\r\n" + host + b"Origin: https://a.b\r\n", b"GET /v1/pose HTTP/1.1\r\nHost: evil\r\n",
                b"POST /v1/info HTTP/1.1\r\n" + host, b"GET /nope HTTP/1.1\r\n" + host + b"Origin:https://c.d\r\n", b"GET\r\n" + host, b"\r\n", b"GET /v1/info HTTP/1.1\r\n",
                b"GET /v1/info HTTP/1.1 x\r\nhost :  LOCALHOST:4711  \r\n\xff\xfe: \xe9\r\nnocolon\r\n", b"get /v1/info HTTP/1.1\r\n" + host,
                b"GET /v1/info HTTP/1.1\r\nHost: evil\r\n" + host, b"GET /v1/stream HTTP/1.1\r\n" + host):
        yield call(lambda: asyncio.run(ask(raw + b"\r\n")))
    yield call(lambda: asyncio.run(ask(b"GET /v1/info")))
    yield call(lambda: asyncio.run(ask(b"x" * 40000)))
    f.pose = None
    yield call(lambda: asyncio.run(ask(b"GET /v1/pose HTTP/1.1\r\n" + host + b"\r\n")))
    f._streams.update(object() for _ in range(c.MAX_CLIENTS))
    yield call(lambda: asyncio.run(ask(b"GET /v1/stream HTTP/1.1\r\n" + host + b"\r\n")))


# --- the runner ---------------------------------------------------------------------------------
def run(name):
    logging.disable(logging.CRITICAL)       # (hundreds of sources that are down on purpose)
    try:
        return list(GROUPS[name]())
    finally:
        logging.disable(logging.NOTSET)


def short(s):
    return hashlib.sha256(s.encode("utf-8", "surrogatepass")).hexdigest()[:8]


class RustReplay(unittest.TestCase):
    def test_the_answers_of_the_old_python(self):
        with open(GOLDEN) as f:
            want = json.load(f)
        self.assertEqual(sorted(want), sorted(GROUPS))
        for name in GROUPS:
            if os.name == "nt" and name in FILES:
                continue
            with self.subTest(name):
                got, w = [short(s) for s in run(name)], want[name].split()
                self.assertGreater(len(w), 100)
                bad = [i for i, (a, b) in enumerate(zip(got, w)) if a != b]
                self.assertEqual((bad[:20], len(got)), ([], len(w)), f"{len(bad)} answers differ from the old Python's")


if __name__ == "__main__":
    if "--dump" in sys.argv:
        DUMP = True
        at = sys.argv.index("--dump") + 1
        names = sys.argv[at + 1:] or list(GROUPS)
        with open(sys.argv[at], "w", errors="backslashreplace") as f:
            for n in names:
                i = -1
                try:
                    for i, s in enumerate(run(n)):
                        f.write(f"{n} {i} {s}".replace("\r", "\\r").replace("\n", "\\n") + "\n")
                except Exception:       # (a case the test itself cannot make)
                    print(n, i, traceback.format_exc()[-700:])
    elif "--record" in sys.argv:
        with open(GOLDEN, "w") as f:
            json.dump({n: " ".join(short(s) for s in run(n)) for n in GROUPS}, f, indent=0)
            f.write("\n")
    else:
        unittest.main()
