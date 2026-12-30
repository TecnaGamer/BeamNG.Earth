"""The baked packs' files after PR #2431 (listed, locked, read and written in Python, the names and rules in Rust)
against the native code it replaced: the packs' bytes, which damaged files are refused and how, which pack answers a
question, and when the folder is read again.

RECORDED holds the answers of the old code: bakepack.py and the native module 739 of commit 1967ddd51 (BAKE_PACK_ABI 2).
To make them again, unpack that commit's server folder somewhere and give it to this file:
    python3 -B server/tests/test_bakepack_port.py --recorded OLD/server
It imports only that folder's modules and prints the table. The answers hold no path, time or text of the system (an
OSError's words are cut off), a NaN is the word "nan", long bytes are a digest, and there is no network: they are the
same on Linux and on Windows. The exit while a thread waits for the packs' lock: test_exit_network."""
import hashlib
import json
import logging
import os
import pprint
import struct
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
OLD = sys.argv[2] if sys.argv[1:2] == ["--recorded"] else None      # (the old code's server folder)
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, OLD or str(HERE.parents[1]))
import bakepack  # noqa: E402
import fast  # noqa: E402
import revisit  # noqa: E402
from _plainkernel import refuse_callbacks  # noqa: E402

ABI = 3
NEW = getattr(fast._ef, "BAKE_PACK_ABI", None) == ABI
MAGIC = b"BNGEBAKE1\n"
T0 = 1_800_000_000


def digest(data):
    return data if len(data) <= 40 else f"{len(data)} bytes {hashlib.sha256(data).hexdigest()[:24]}"


def plain(value):
    """value for the table: no NaN, bytes as digest()."""
    if isinstance(value, float) and value != value:
        return "nan"
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(plain(v) for v in value)
    return digest(value) if isinstance(value, bytes) else value


class Folder:
    """A cache folder with a bake folder in it, and bakepack's log lines meanwhile."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = self.tmp.name
        self.bake = os.path.join(self.cache, "bake")
        os.mkdir(self.bake)
        self.lines = []
        self.handler = logging.Handler()
        self.handler.emit = lambda r: self.lines.append(f"{r.levelname} {self.said(r.getMessage())}")
        self.level = bakepack.log.level
        bakepack.log.addHandler(self.handler)
        bakepack.log.setLevel(logging.DEBUG)
        return self

    def __exit__(self, *_error):
        bakepack.log.removeHandler(self.handler)
        bakepack.log.setLevel(self.level)
        bakepack._packs.pop(self.cache, None)
        bakepack._seen.pop(self.cache, None)
        self.tmp.cleanup()

    def said(self, text):
        return text.partition("[Errno")[0].replace(self.cache, "CACHE").replace(os.sep, "/")

    def path(self, name):
        return os.path.join(self.bake, name)

    def put(self, name, data, at=T0):
        with open(self.path(name), "wb") as fh:
            fh.write(data)
        os.utime(self.path(name), (at, at))
        return self.path(name)

    def read(self, name):
        with open(self.path(name), "rb") as fh:
            return fh.read()

    def names(self):
        return sorted(os.listdir(self.bake))

    def call(self, function, *args):
        """The answer, or the exception's type (and its words, where they are the project's own or json's)."""
        try:
            return plain(function(*args))
        except Exception as error:
            words = type(error).__name__
            return f"{words}: {self.said(str(error))}" if type(error) is ValueError and "seek" not in str(error) else words


def pack(meta=None, items=None, body=b"", magic=MAGIC, index=None, length=None):
    """A pack file's bytes, made here and not by Writer."""
    if index is None:
        index = json.dumps({"meta": meta, "items": items}).encode()
    return magic + struct.pack("<Q", len(index) if length is None else length) + index + body


META = {"bake_format": 1, "plans_format": 5, "facts_format": 7, "frames": [1, 2], "signature": "s1",
        "switches": {"BNE_A": "on"}, "versions": {"overture": "2026-12-16.0", "lanes": {"de": 3}, "rails": None}}
GOOD = pack(META, {"k": [0, 5], "l": [5, 3]}, b"helloyou")


# --- Writer ----------------------------------------------------------------------------------------------------------

def written(rows, meta):
    with Folder() as f:
        w = bakepack.Writer(f.path("w.bnge"))
        during = f.names()
        for key, data in rows:
            w.add(key, data)
        count = w.close(meta)
        data = f.read("w.bnge")
        got = bakepack.Pack(f.path("w.bnge"))
        return {"during": during, "count": count, "items": w.items, "end": w.off, "files": f.names(),
                "index": data[18:18 + struct.unpack("<Q", data[10:18])[0]].decode() if len(rows) < 3 else None,
                "file": f"{len(data)} bytes {hashlib.sha256(data).hexdigest()[:24]}",
                "read": plain([got.get(key) for key, _data in rows])}


def failed_write():
    """The disk is full at the second item: it is not in the index, the next one is at its place."""
    with Folder() as f:
        w = bakepack.Writer(f.path("w.bnge"))
        w.add("a", b"first")
        real = w.body

        def full(_data):
            raise OSError("full")

        w.body = types.SimpleNamespace(write=full)
        said = f.call(w.add, "b", b"second")
        state = dict(w.items), w.off
        w.body = real
        w.add("c", b"third")
        w.close({})
        got = bakepack.Pack(f.path("w.bnge"))
        return said, state, [got.get(k) for k in "abc"]


def failed_publication():
    """The rename fails: the pack that was there stays."""
    with Folder() as f:
        f.put("w.bnge", GOOD)
        w = bakepack.Writer(f.path("w.bnge"))
        w.add("a", b"new")

        def refused(_src, _dst):
            raise PermissionError("in use")

        with mock.patch.object(os, "replace", refused):
            said = f.call(w.close, {})
        return said, f.names(), f.read("w.bnge") == GOOD


WRITER = {
    "write: no items": lambda: written([], {}),
    "write: a doubled key": lambda: written([("k", b"one"), ("k", b"another")], {"z": 1, "a": [None, 0.5]}),
    "write: an empty item": lambda: written([("k", b""), ("l", b"x")], {"x": 1}),
    "write: a key and a meta beyond ASCII": lambda: written([("facts/\u00fc/\u6771", b"1")], {"\u00e9": "\u00df"}),
    "write: a body over 1 MiB": lambda: written([("a", bytes(range(256)) * 4096), ("b", b"tail"), ("c", b"end")], {}),
    "write: a full disk": failed_write,
    "write: the rename fails": failed_publication,
}


# --- Pack ------------------------------------------------------------------------------------------------------------

def opened(data, *keys):
    with Folder() as f:
        path = f.put("p.bnge", data)

        def read():
            p = bakepack.Pack(path)
            return {"base": p.base, "meta": "META" if p.meta == META else p.meta, "items": p.items,
                    "get": {key: f.call(p.get, key) for key in keys or p.items}}
        return f.call(read)


def replaced():
    """The file is cut or gone after its index was read."""
    with Folder() as f:
        p = bakepack.Pack(f.put("p.bnge", GOOD))
        f.put("p.bnge", GOOD[:-2])
        cut = [p.get("k"), p.get("l")]
        os.remove(f.path("p.bnge"))
        return cut, f.call(p.get, "k"), p.get("none")


INDEX = json.dumps({"meta": {"a": 1}, "items": {"k": [0, 2]}}).encode()
FILES = {
    "good": GOOD,
    "another magic": b"BNGEBAKE2\n" + GOOD[10:],
    "an empty file": b"",
    "cut in the magic": GOOD[:7],
    "cut after the magic": GOOD[:10],
    "cut in the length": GOOD[:15],
    "cut after the length": GOOD[:18],
    "cut in the index": GOOD[:40],
    "cut after the index": GOOD[:-8],
    "cut in the last item": GOOD[:-1],
    "a longer file": GOOD + b"more",
    "a length over the file, no items' bytes": pack(index=INDEX, length=len(INDEX) + 100),
    "a length over the file": pack(index=INDEX, length=len(INDEX) + 100, body=b"ab"),
    "a length one short": pack(index=INDEX, length=len(INDEX) - 1, body=b"ab"),
    "a length of 0": pack(index=INDEX, length=0),
    "a length of 2**63": pack(index=INDEX, length=2 ** 63),
    "no meta, no items": pack(index=b"{}"),
    "null meta and items": pack(),
    "zeros for meta and items": pack(0, 0),
    "the index is a list": pack(index=b"[]"),
    "the index is null": pack(index=b"null"),
    "not UTF-8": pack(index=b'{"meta": {"\xff": 1}}'),
    "a byte order mark": pack(index=b"\xef\xbb\xbf{}"),
    "beyond ASCII, raw": pack(index='{"meta": {"\u00e9": 1}, "items": {"\u6771": [0, 1]}}'.encode(), body=b"x"),
    "a NaN in the meta": pack({"a": float("nan")}, {}),
}
POSITIONS = {"text": ["0", 2], "short": [0], "empty": [], "before": [-1, 2], "far before": [-10000, 2], "past": [50, 1],
             "past, empty": [50, 0], "text length": [0, "2"], "all": [0, -1], "null length": [0, None], "float length": [0, 2.0],
             "float": [0.0, 2], "true": [True, True], "null": None, "object": {"0": 1}, "word": "ab", "three": [0, 2, 9],
             "number": 3}
PACKS = {
    **{f"file: {name}": lambda data=data: opened(data) for name, data in FILES.items()},
    "file: an unknown key": lambda: opened(GOOD, "k", "m", ""),
    "file: odd positions": lambda: opened(pack({}, POSITIONS, b"abc"))["get"],
    "file: cut or gone after its index was read": replaced,
}


# --- packs -----------------------------------------------------------------------------------------------------------

def held(packs):
    return [(os.path.basename(p.path), len(p.items)) for p in packs]


def listed_again():
    with Folder() as f:
        f.put("a.bnge", GOOD)
        first = bakepack.packs(f.cache)
        out = [held(first), bakepack.packs(f.cache) is first]
        f.put("a.bnge", GOOD, T0 + 10)                                          # (another time)
        second = bakepack.packs(f.cache)
        out += [second is first, bakepack.packs(f.cache) is second]
        f.put("a.bnge", pack(META, {"k": [0, 5]}, b"hello"), T0 + 10)           # (the same time, another size)
        third = bakepack.packs(f.cache)
        out += [third is second, held(third)]
        f.put("0.bnge", GOOD)                                                   # (one more)
        out += [held(bakepack.packs(f.cache))]
        os.remove(f.path("a.bnge"))
        os.remove(f.path("0.bnge"))
        out += [bakepack.packs(f.cache), f.lines]
        return out


def damaged_beside():
    with Folder() as f:
        f.put("b.bnge", GOOD)
        f.put("a.bnge", b"<html>")
        f.put("c.bnge", GOOD[:40])
        os.mkdir(f.path("d.bnge"))
        got = bakepack.packs(f.cache)
        warned = len(f.lines)
        return held(got), bakepack.packs(f.cache) is got, len(f.lines) == warned, f.lines


def other_files():
    with Folder() as f:
        for name in ("a.bnge.part", "a.bnge.tmp", "a.bnge.tmp.body", "index.json", "bnge", "a.bnge2"):
            f.put(name, GOOD)
        return bakepack.packs(f.cache), f.lines


def no_folder():
    with Folder() as f:
        return bakepack.packs(os.path.join(f.cache, "none")), f.lines, os.path.join(f.cache, "none") in bakepack._seen


def error_in_a_pack():
    """An exception that is no OSError or ValueError goes up: nothing is kept, the lock is free."""
    with Folder() as f:
        f.put("a.bnge", GOOD)
        f.put("b.bnge", GOOD[:15])
        said = [f.call(lambda: held(bakepack.packs(f.cache))) for _ in range(2)]
        state = bakepack._lock.locked(), f.cache in bakepack._seen, f.cache in bakepack._packs
        f.put("b.bnge", GOOD)
        return said, state, held(bakepack.packs(f.cache)), f.lines


class Lock:
    """bakepack._lock that says when a thread comes to it."""

    def __init__(self):
        self.lock, self.came = threading.Lock(), threading.Semaphore(0)

    def __enter__(self):
        self.came.release()
        return self.lock.__enter__()

    def __exit__(self, *error):
        return self.lock.__exit__(*error)


def two_threads():
    """The second asks while the first reads the pack: one reading, one list."""
    lock, reads, go, got = Lock(), [], threading.Event(), []

    class Slow(bakepack.Pack):
        def __init__(self, path):
            reads.append(os.path.basename(path))
            go.wait(20)
            super().__init__(path)

    with Folder() as f, mock.patch.object(bakepack, "_lock", lock), mock.patch.object(bakepack, "Pack", Slow):
        f.put("a.bnge", GOOD)
        threads = [threading.Thread(target=lambda: got.append(bakepack.packs(f.cache)), daemon=True) for _ in range(2)]
        for t in threads:
            t.start()
        came = [lock.came.acquire(timeout=20) for _ in threads]
        go.set()
        for t in threads:
            t.join(20)
        return came, reads, len(got), got[0] is got[1], held(got[0])


LISTS = {
    "packs: read again when a file changes": listed_again,
    "packs: damaged ones beside a good one": damaged_beside,
    "packs: other files": other_files,
    "packs: no folder": no_folder,
    "packs: an error goes up": error_in_a_pack,
    "packs: two threads at once": two_threads,
}


# --- find ------------------------------------------------------------------------------------------------------------

def found(files, expect, key="k"):
    with Folder() as f:
        for name, data in files.items():
            f.put(name, data)
        return f.call(bakepack.find, f.cache, key, expect)


def changed(**values):
    return {**META, **values}


EXPECTS = {
    "all of it": META,
    "nothing": {},
    "a part": {"signature": "s1"},
    "another bake_format": changed(bake_format=2),
    "another plans_format": changed(plans_format=6),
    "another facts_format": changed(facts_format=8),
    "another frame": changed(frames=[1, 3]),
    "frames as a tuple": changed(frames=(1, 2)),
    "another signature": changed(signature="s2"),
    "another switch": changed(switches={"BNE_A": "off"}),
    "no switch": changed(switches={}),
    "one more switch": changed(switches={"BNE_A": "on", "BNE_B": "on"}),
    "another release": changed(versions={**META["versions"], "overture": "2026-12-23.0"}),
    "another country's version": changed(versions={**META["versions"], "lanes": {"de": 4}}),
    "a version known now": changed(versions={**META["versions"], "rails": "r1"}),
    "one version less": changed(versions={"overture": "2026-12-16.0"}),
    "a key the pack lacks": changed(other=1),
    "a key the pack lacks, None": changed(other=None),
    "a float for a number": changed(bake_format=1.0),
    "a word for a number": changed(bake_format="1"),
    "None for a number": changed(plans_format=None),
}


def pack_of(word, **meta):
    return pack({**META, **meta}, {"k": [0, len(word)]}, word)


SHORT = pack(META, {"k": [0, 5]}, b"hell")


def unread(cache, session):
    """Without a cache folder, and in an endpoint session, nothing is listed."""
    def poison(*_a):
        raise AssertionError("listed")

    with Folder() as f, mock.patch.object(revisit, "endpoint_session", lambda: session):
        f.put("a.bnge", GOOD)
        with mock.patch.object(os, "listdir", poison):
            return f.call(bakepack.find, f.cache if cache is True else cache, "k", META)


FIND = {
    **{f"find: {name}": lambda expect=expect: found({"a.bnge": GOOD}, expect) for name, expect in EXPECTS.items()},
    "find: a NaN is no match": lambda: found({"a.bnge": pack_of(b"x", plans_format=float("nan"))},
                                             changed(plans_format=float("nan"))),
    "find: an unknown key": lambda: found({"a.bnge": GOOD}, META, "m"),
    "find: the first by name": lambda: found({"b.bnge": pack_of(b"b"), "a.bnge": pack_of(b"a")}, META),
    "find: the first is short": lambda: found({"a.bnge": SHORT, "b.bnge": pack_of(b"b")}, META),
    "find: both are short": lambda: found({"a.bnge": SHORT, "b.bnge": SHORT}, META),
    "find: the first is another's": lambda: found({"a.bnge": pack_of(b"a", signature="s2"), "b.bnge": pack_of(b"b")}, META),
    "find: the first lacks the key": lambda: found({"a.bnge": pack(META, {"l": [0, 1]}, b"a"), "b.bnge": pack_of(b"b")}, META),
    "find: the first is damaged": lambda: found({"a.bnge": b"no pack", "b.bnge": pack_of(b"b")}, META),
    "find: a null position": lambda: found({"a.bnge": pack(META, {"k": None}), "b.bnge": pack_of(b"b")}, META),
    "find: an empty item": lambda: found({"a.bnge": pack_of(b"")}, META),
    "find: no packs": lambda: found({}, META),
    "find: no cache folder": lambda: [unread(cache, False) for cache in (None, "")],
    "find: an endpoint session": lambda: unread(True, True),
}


# --- the release's index ---------------------------------------------------------------------------------------------

def index_of(files):
    with Folder() as f:
        for name, data in files.items():
            f.put(name, data)
        return f.call(bakepack.index_of, f.bake)


def index_read(data):
    with Folder() as f:
        return f.call(bakepack._read_index, f.put("index.json", data) if data is not None else f.path("index.json"))


INDEXES = {
    "index of: two packs": lambda: index_of({
        "b.bnge": pack({"bbox": [1, 2.5, 3, 4], "made": "2026", "Made": 1, "\u00e9": {"bbox": 1}}, {"k": [0, 1], "l": [1, 1]}, b"xy"),
        "a.bnge": pack({"made": None, "x": 1}, {}), "c.bnge.part": b"", "index.json": b"{}"}),
    "index of: no packs": lambda: index_of({}),
    "index of: a damaged pack": lambda: index_of({"a.bnge": GOOD, "b.bnge": b"no pack at all"}),
    "index of: a meta that is a list": lambda: index_of({"a.bnge": pack([1], {})}),
    "index read": lambda: [index_read(data) for data in (
        b'{"packs": []}', b'{"packs":\r\n [1]}', b"{}", b"[]", b"null", b"3", b'"packs"', b"", b"<html>", b'{"a": "\xff"}',
        b"\xef\xbb\xbf{}", b'{"a": NaN}', '{"a": "\u6771"}'.encode(), None)],
}

GROUPS = {"writer": WRITER, "packs' files": PACKS, "lists": LISTS, "find": FIND, "indexes": INDEXES}

RECORDED = {
    'write: no items':
        {'during': ['w.bnge.tmp.body'],
         'count': 0,
         'items': {},
         'end': 0,
         'files': ['w.bnge'],
         'index': '{"items": {}, "meta": {}}',
         'file': '43 bytes bfcf84584ab363448dbcbc3e',
         'read': []},
    'write: a doubled key':
        {'during': ['w.bnge.tmp.body'],
         'count': 1,
         'items': {'k': [0, 3]},
         'end': 3,
         'files': ['w.bnge'],
         'index': '{"items": {"k": [0, 3]}, "meta": {"a": [null, 0.5], "z": 1}}',
         'file': '81 bytes 0bda4940ee4ab62a1fc78777',
         'read': [b'one', b'one']},
    'write: an empty item':
        {'during': ['w.bnge.tmp.body'],
         'count': 2,
         'items': {'k': [0, 0], 'l': [0, 1]},
         'end': 1,
         'files': ['w.bnge'],
         'index': '{"items": {"k": [0, 0], "l": [0, 1]}, "meta": {"x": 1}}',
         'file': '74 bytes c08c45feea3355439bbe417c',
         'read': [b'', b'x']},
    'write: a key and a meta beyond ASCII':
        {'during': ['w.bnge.tmp.body'],
         'count': 1,
         'items': {'facts/ü/東': [0, 1]},
         'end': 1,
         'files': ['w.bnge'],
         'index': '{"items": {"facts/\\u00fc/\\u6771": [0, 1]}, "meta": {"\\u00e9": "\\u00df"}}',
         'file': '91 bytes 37c542b779d157893d3ec333',
         'read': [b'1']},
    'write: a body over 1 MiB':
        {'during': ['w.bnge.tmp.body'],
         'count': 3,
         'items': {'a': [0, 1048576], 'b': [1048576, 4], 'c': [1048580, 3]},
         'end': 1048583,
         'files': ['w.bnge'],
         'index': None,
         'file': '1048681 bytes 87c1513ff1697bc27b5167d4',
         'read': ['1048576 bytes fbbab289f7f94b25736c58be', b'tail', b'end']},
    'write: a full disk': ('OSError', ({'a': [0, 5]}, 5), [b'first', None, b'third']),
    'write: the rename fails': ('PermissionError', ['w.bnge', 'w.bnge.tmp'], True),
    'file: good':
        {'base': 264, 'meta': 'META', 'items': {'k': [0, 5], 'l': [5, 3]}, 'get': {'k': b'hello', 'l': b'you'}},
    'file: another magic': 'ValueError: CACHE/bake/p.bnge: not a bake pack',
    'file: an empty file': 'ValueError: CACHE/bake/p.bnge: not a bake pack',
    'file: cut in the magic': 'ValueError: CACHE/bake/p.bnge: not a bake pack',
    'file: cut after the magic': 'error',
    'file: cut in the length': 'error',
    'file: cut after the length': 'JSONDecodeError',
    'file: cut in the index': 'JSONDecodeError',
    'file: cut after the index':
        {'base': 264, 'meta': 'META', 'items': {'k': [0, 5], 'l': [5, 3]}, 'get': {'k': None, 'l': None}},
    'file: cut in the last item':
        {'base': 264, 'meta': 'META', 'items': {'k': [0, 5], 'l': [5, 3]}, 'get': {'k': b'hello', 'l': None}},
    'file: a longer file':
        {'base': 264, 'meta': 'META', 'items': {'k': [0, 5], 'l': [5, 3]}, 'get': {'k': b'hello', 'l': b'you'}},
    "file: a length over the file, no items' bytes":
        {'base': 160, 'meta': {'a': 1}, 'items': {'k': [0, 2]}, 'get': {'k': None}},
    'file: a length over the file': 'JSONDecodeError',
    'file: a length one short': 'JSONDecodeError',
    'file: a length of 0': 'JSONDecodeError',
    'file: a length of 2**63': 'OverflowError',
    'file: no meta, no items': {'base': 20, 'meta': {}, 'items': {}, 'get': {}},
    'file: null meta and items': {'base': 47, 'meta': {}, 'items': {}, 'get': {}},
    'file: zeros for meta and items': {'base': 41, 'meta': {}, 'items': {}, 'get': {}},
    'file: the index is a list': 'AttributeError',
    'file: the index is null': 'AttributeError',
    'file: not UTF-8': 'UnicodeDecodeError',
    'file: a byte order mark': 'JSONDecodeError',
    'file: beyond ASCII, raw': {'base': 63, 'meta': {'é': 1}, 'items': {'東': [0, 1]}, 'get': {'東': b'x'}},
    'file: a NaN in the meta': {'base': 51, 'meta': {'a': 'nan'}, 'items': {}, 'get': {}},
    'file: an unknown key':
        {'base': 264, 'meta': 'META', 'items': {'k': [0, 5], 'l': [5, 3]}, 'get': {'k': b'hello', 'm': None, '': None}},
    'file: odd positions':
        {'text': 'TypeError',
         'short': 'IndexError',
         'empty': 'IndexError',
         'before': b'}a',
         'far before': 'OSError',
         'past': None,
         'past, empty': b'',
         'text length': 'TypeError',
         'all': None,
         'null length': None,
         'float length': 'TypeError',
         'float': 'TypeError',
         'true': b'b',
         'null': None,
         'object': 'KeyError',
         'word': 'TypeError',
         'three': b'ab',
         'number': 'TypeError'},
    'file: cut or gone after its index was read': ([b'hello', None], 'FileNotFoundError', None),
    'packs: read again when a file changes':
        [[('a.bnge', 2)], True, False, True, False, [('a.bnge', 1)], [('0.bnge', 2), ('a.bnge', 1)], [],
         ['INFO bake packs: a.bnge (2 items)', 'INFO bake packs: a.bnge (2 items)', 'INFO bake packs: a.bnge (1 items)',
          'INFO bake packs: 0.bnge (2 items), a.bnge (1 items)']],
    'packs: damaged ones beside a good one':
        ([('b.bnge', 2)], True, True,
         ['WARNING bake pack a.bnge: CACHE/bake/a.bnge: not a bake pack',
          'WARNING bake pack c.bnge: Unterminated string starting at: line 1 column 11 (char 10)',
          'WARNING bake pack d.bnge: ', 'INFO bake packs: b.bnge (2 items)']),
    'packs: other files': ([], []),
    'packs: no folder': ([], [], False),
    'packs: an error goes up':
        (['error', 'error'], (False, False, False), [('a.bnge', 2), ('b.bnge', 2)],
         ['INFO bake packs: a.bnge (2 items), b.bnge (2 items)']),
    'packs: two threads at once': ([True, True], ['a.bnge'], 2, True, [('a.bnge', 2)]),
    'find: all of it': b'hello',
    'find: nothing': b'hello',
    'find: a part': b'hello',
    'find: another bake_format': None,
    'find: another plans_format': None,
    'find: another facts_format': None,
    'find: another frame': None,
    'find: frames as a tuple': None,
    'find: another signature': None,
    'find: another switch': None,
    'find: no switch': None,
    'find: one more switch': None,
    'find: another release': None,
    "find: another country's version": None,
    'find: a version known now': None,
    'find: one version less': None,
    'find: a key the pack lacks': None,
    'find: a key the pack lacks, None': b'hello',
    'find: a float for a number': b'hello',
    'find: a word for a number': None,
    'find: None for a number': None,
    'find: a NaN is no match': None,
    'find: an unknown key': None,
    'find: the first by name': b'a',
    'find: the first is short': b'b',
    'find: both are short': None,
    "find: the first is another's": b'b',
    'find: the first lacks the key': b'b',
    'find: the first is damaged': b'b',
    'find: a null position': b'b',
    'find: an empty item': b'',
    'find: no packs': None,
    'find: no cache folder': [None, None],
    'find: an endpoint session': None,
    'index of: two packs':
        {'packs': [{'name': 'a.bnge', 'size': 63, 'bbox': None, 'meta': {'x': 1}, 'items': 0},
                   {'name': 'b.bnge',
                    'size': 141,
                    'bbox': [1, 2.5, 3, 4],
                    'meta': {'Made': 1, 'é': {'bbox': 1}},
                    'items': 2}]},
    'index of: no packs': {'packs': []},
    'index of: a damaged pack': 'ValueError: CACHE/bake/b.bnge: not a bake pack',
    'index of: a meta that is a list': 'AttributeError',
    'index read':
        [{'packs': []}, {'packs': [1]}, {}, None, None, None, None, None, None, None, None, {'a': 'nan'}, {'a': '東'},
         None],
}


class Guarded:
    """The real native module; the calls of the files' steps take plain values only: with a file or a lock among them,
    a wait could run under a native call."""
    PLAIN = ("bp_prefix", "bp_payload_start", "bp_check_magic", "bp_record_item", "bp_fields", "bp_position", "bp_complete",
             "bp_index_document", "bp_index_row", "bp_names", "bp_eligible")

    def __init__(self):
        self.called = set()

    def __getattr__(self, name):
        value = getattr(fast._ef, name)
        if name not in self.PLAIN:
            return value

        def call(*args):
            refuse_callbacks(args)
            self.called.add(name)
            return value(*args)
        return call


@unittest.skipUnless(NEW, f"needs the native module 742 with BAKE_PACK_ABI {ABI}")
class PortTest(unittest.TestCase):
    maxDiff = None

    def same(self, group):
        bakepack._bp_native()                                   # (_bp_ctx, before its module is replaced)
        guard = Guarded()
        with mock.patch.object(bakepack, "_bp_api", guard):
            for name, case in GROUPS[group].items():
                with self.subTest(name):
                    self.assertEqual(case(), RECORDED[name])
        return guard.called

    def test_writer(self):
        self.assertLessEqual({"bp_prefix", "bp_record_item"}, self.same("writer"))

    def test_the_files_of_packs(self):
        self.assertLessEqual({"bp_check_magic", "bp_payload_start", "bp_fields", "bp_position", "bp_complete"},
                             self.same("packs' files"))

    def test_the_list_of_packs(self):
        self.assertIn("bp_names", self.same("lists"))

    def test_find(self):
        self.assertIn("bp_eligible", self.same("find"))

    def test_the_releases_index(self):
        self.assertLessEqual({"bp_index_document", "bp_index_row"}, self.same("indexes"))

    def test_every_answer_is_asked(self):
        self.assertEqual(set(RECORDED), {name for cases in GROUPS.values() for name in cases})


class ModuleTest(unittest.TestCase):
    """bakepack.py and its native module from different sources."""

    def test_another_module_is_refused_before_a_file_is_touched(self):
        def poison(*_a, **_k):
            raise AssertionError("a file was touched")

        calls = {"Writer": lambda: bakepack.Writer("x.bnge"), "Pack": lambda: bakepack.Pack("x.bnge"),
                 "packs": lambda: bakepack.packs("x"), "find": lambda: bakepack.find("x", "k", {}),
                 "_read_index": lambda: bakepack._read_index("x"), "index_of": lambda: bakepack.index_of("x")}
        for have in (None, 1, 2, 4):
            marker = {} if have is None else {"BAKE_PACK_ABI": have}
            # (the two road_swap names: fast.require asks for them too)
            module = types.SimpleNamespace(VERSION=742, road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2, **marker)
            for name, call in calls.items():
                with self.subTest(name, have=have), mock.patch.object(fast, "_ef", module), \
                        mock.patch.object(bakepack, "_bp_api", None), mock.patch.object(os, "listdir", poison), \
                        mock.patch("builtins.open", poison), \
                        self.assertRaisesRegex(fast.NativeMissing, f"BAKE_PACK_ABI {ABI}, .* has {have or 'none'}"):
                    call()

    @unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 742, "needs a native module of 742 or newer")
    def test_module_742_has_the_steps(self):
        """A 742 built before PR #2431 passes the version check: it must not turn the tests above into skips."""
        self.assertEqual(getattr(fast._ef, "BAKE_PACK_ABI", None), ABI)


if __name__ == "__main__":
    if OLD:
        assert Path(bakepack.__file__).resolve().parent == Path(OLD).resolve() == Path(fast._ef.__file__).resolve().parent
        print("RECORDED = {")
        for name, case in ((name, case) for cases in GROUPS.values() for name, case in cases.items()):
            text = pprint.pformat(case(), width=112, compact=True, sort_dicts=False)
            print(f"    {name!r}: {text}," if len(name + text) < 100 and "\n" not in text else
                  f"    {name!r}:\n        " + text.replace("\n", "\n        ") + ",")
        print("}")
    else:
        unittest.main()
