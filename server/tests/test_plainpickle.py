"""plainpickle.load: the app's pickled working files (a geotile's skin inputs, the parsed airports) read back equal to
what was written, in every pickle protocol they are written in, and a file with anything else in it refused and made
again. No network."""
import io
import os
os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                                                       "regional"))     # (as test_blockworker: the tests' slice)
import pickle
import sys
import tempfile
import unittest
from collections import Counter, OrderedDict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import airportfixtures as af  # noqa: E402
import airports  # noqa: E402
import blockworker  # noqa: E402
import plainpickle  # noqa: E402
import roads  # noqa: E402
import roadsurf3  # noqa: E402


def read(data, classes=None):
    return plainpickle.load(io.BytesIO(data), classes)


class Folder:
    """Pickled as a call that makes a folder."""

    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return os.makedirs, (self.path,)


def skin_inputs():
    """Skin inputs with each kind of record _write_geo_content puts in them."""
    look = {"m": "line_white", "tl": 12.0, "p": 6, "layer": "mark", "dash": (3.0, 9.0)}
    line = np.array([[0.0, 0.0, 1.0], [10.0, 0.5, 1.25], [20.0, 1.0, 1.5]])
    deck = dict(roads._chunk({"m": "asphalt", "tl": 10.0, "p": 1}, 7.0, line), deck=True, fixed=True, fid="w1",
                ws=[7.0, 7.1, 7.2], jn=line, abut=[(1.0, 2.0)], sk0=None, tdir=np.int64(-1), dd=np.float64(1.25))
    v = np.array([[0.0, 0.0], [4.0, 0.0], [4.0, 4.0], [0.0, 4.0]])
    tri = roadsurf3._tri_chunk(v, v / 4.0, np.array([[0, 1, 2], [0, 2, 3]]), "asphalt", 10.0, 1, "base")
    tri.update(deck_z=np.arange(4.0), rs_face=True, deck_runs=[dict(edge=line[:, :2], z=line[:, 2], v=None, fid=None)])
    walks = [{"pts": line, "side": 1, "caps": (True, np.bool_(False)), "ramps": [], "w": 1.8, "fid": np.str_("wé1"),
              "end_n": ((line[0, :2].copy(), line[1, :2].copy()), None), "drives": [(0.0, 3.0)]},
             {"disc": {"ring": np.asfortranarray(line), "apex": line.mean(0), "mat": 7, "h": 0.15, "dome": 0.0},
              "fid": "island"},
             {"corner": {"arc": line, "outer": [tuple(q) for q in line], "inward": line[::-1, :2], "fill": None}},
             {"town": {"pts": np.zeros((0, 3)), "tri": np.zeros((0, 3), np.int64), "mat": np.array([1, 2], np.uint8),
                       "edges": np.array([True, False])}}]
    return {"chunks": [roads._chunk(look, 0.12, line), deck, tri], "ctx": [deck], "walks": walks, "h": "0123456789ab",
            "cliff_strips": [dict(run=line, faces=np.zeros((2, 3, 3)), normals=np.ones((2, 3, 3), np.float32),
                                  albedo=np.full((400, 3, 3), 0.5))],
            "surface_until": 1.5e9, "surface_short": True}


class PlainPickleTest(unittest.TestCase):
    def same(self, a, b, at="inputs"):
        self.assertIs(type(a), type(b), at)
        if isinstance(a, np.ndarray):
            self.assertEqual((a.dtype, a.shape, a.flags.f_contiguous, a.flags.writeable),
                             (b.dtype, b.shape, b.flags.f_contiguous, b.flags.writeable), at)
            self.assertEqual(a.tobytes(), b.tobytes(), at)
        elif isinstance(a, dict):
            self.assertEqual(list(a), list(b), at)
            for k in a:
                self.same(a[k], b[k], f"{at}.{k}")
        elif isinstance(a, (list, tuple)):
            self.assertEqual(len(a), len(b), at)
            for i, (x, y) in enumerate(zip(a, b)):
                self.same(x, y, f"{at}[{i}]")
        else:
            self.assertEqual(a, b, at)

    def test_skin_inputs_read_as_pickle_reads_them(self):
        inputs = skin_inputs()
        for protocol in (4, 5):
            with self.subTest(protocol=protocol):
                data = pickle.dumps(inputs, protocol=protocol)
                got = read(data)
                self.same(got, pickle.loads(data))
                self.assertEqual(pickle.dumps(got["walks"][0]["pts"], protocol=4),
                                 pickle.dumps(inputs["walks"][0]["pts"], protocol=4))

    def test_every_dtype(self):
        for name, dtype in plainpickle.DTYPES.items():
            for protocol in (4, 5):
                for a in (np.arange(6).reshape(2, 3).astype(dtype), np.arange(6).reshape(2, 3).astype(dtype)[:, ::2]):
                    with self.subTest(dtype=name, protocol=protocol, shape=a.shape):
                        data = pickle.dumps([a, a[0, 0]], protocol=protocol)
                        self.same(read(data), pickle.loads(data))

    def test_the_parsed_airports(self):
        db = af.db()
        store = airports.Store.__new__(airports.Store)
        with tempfile.TemporaryDirectory() as d:
            store._keep_parsed(d, db)
            got = store._parsed(d)
            self.assertIsInstance(got, airports.AirportDB)
            self.assertEqual((got.airports, got.runways, got.helipads, got.stats, got.snapshot),
                             (db.airports, db.runways, db.helipads, db.stats, db.snapshot))
            self.assertIs(type(got.stats), Counter)
            for k, v in db.__dict__.items():
                if isinstance(v, np.ndarray):
                    np.testing.assert_array_equal(getattr(got, k), v, k)

    def test_other_names_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            made = os.path.join(d, "made")
            for what in (Folder(made), {"chunks": [Folder(made)]}, np.array([Folder(made)], object)):
                for protocol in (0, 2, 4, 5):
                    with self.subTest(what=type(what).__name__, protocol=protocol):
                        with self.assertRaises(pickle.UnpicklingError):
                            read(pickle.dumps(what, protocol=protocol), airports.PARSED_TYPES)
                        self.assertFalse(os.path.exists(made))
        for what in (OrderedDict(a=1), np.array([None]), np.array(["a"]), np.zeros(2, [("a", "f8")]), len, Path):
            with self.subTest(what=repr(what)), self.assertRaises(pickle.UnpicklingError):
                read(pickle.dumps(what, protocol=4))
        with self.assertRaises(pickle.UnpicklingError, msg="a class only its own caller names"):
            read(pickle.dumps(Counter("ab")))

    def test_a_class_keeps_its_own_state(self):
        for name in ("collections\nCounter", "airports\nAirport", "airports\nAirportDB"):
            # (the class itself with a state (None, {"probe": 7}) set on it)
            data = b"\x80\x04c" + name.encode() + b"\nN}(X\x05\x00\x00\x00probeK\x07u\x86b."
            with self.subTest(name), self.assertRaises(pickle.UnpicklingError):
                read(data, airports.PARSED_TYPES)
        self.assertFalse([c for c in (Counter, airports.Airport, airports.AirportDB) if hasattr(c, "probe")])

    def test_a_dtype_keeps_its_own_state(self):
        # (numpy.dtype("f8", False, True) with another state set on it: this file's array and the next one's as ever)
        data = (b"\x80\x04cnumpy\ndtype\n(X\x02\x00\x00\x00f8\x89\x88tR(K\x03X\x01\x00\x00\x00|NNNK\x01K\x01K?tb.")
        got = read(data)
        self.assertEqual((got, got.itemsize, got.hasobject), (np.dtype("f8"), 8, False))
        a = np.array([1.5, 2.5])
        self.same(read(pickle.dumps(a, protocol=4)), a)

    def test_damaged_files(self):
        data = pickle.dumps(skin_inputs(), protocol=4)
        for bad in (b"", data[:len(data) // 2], b"not a pickle", b"\x80\x04]K\x01s."):
            with self.subTest(bad=bad[:12]), self.assertRaises((EOFError, pickle.UnpicklingError)):
                read(bad)


class CallersTest(unittest.TestCase):
    def test_skin_inputs_are_made_again(self):
        key = "test_plain_inputs"
        self.addCleanup(blockworker._geo_inputs.pop, key, None)
        with tempfile.TemporaryDirectory() as out:
            made = os.path.join(out, "made")
            p = os.path.join(out, blockworker.geo_names(key)["inputs"])
            blockworker._write_bytes(p, pickle.dumps({"h": Folder(made)}, protocol=4))
            built = []

            def content(fresh=False):       # (asked for before: its result is there, the file as it was)
                built.append(fresh)
                if fresh:
                    blockworker._write_bytes(p, pickle.dumps({"h": "again"}, protocol=4))
            with self.assertLogs("earthd.blockworker", "WARNING"):
                self.assertEqual(blockworker._skin_inputs(key, out, content), {"h": "again"})
            self.assertEqual(built, [False, True])
            self.assertFalse(os.path.exists(made))
            for bad in (b"", pickle.dumps([1], protocol=4)):        # (cut short; not a dict)
                blockworker._write_bytes(p, bad)
                self.assertEqual(blockworker._skin_inputs(key, out, content), {"h": "again"})
            self.assertEqual(built, [False, True] * 3)

    def test_airports_are_parsed_again(self):
        store = airports.Store.__new__(airports.Store)
        with tempfile.TemporaryDirectory() as d:
            made = os.path.join(d, "made")
            with open(os.path.join(d, f"parsed.v{airports.Store.PARSED_V}.pickle"), "wb") as f:
                pickle.dump(Folder(made), f)
            self.assertIsNone(store._parsed(d))
            self.assertFalse(os.path.exists(made))


if __name__ == "__main__":
    unittest.main()
