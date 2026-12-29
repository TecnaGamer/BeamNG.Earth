"""mapgeom.py: the map features' geometry helpers."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mapgeom  # noqa: E402
class DropHugeTest(unittest.TestCase):
    """GitHub #413: an OpenStreetMap "building" of 15.8 km2 roofed a whole city."""

    def test_city_sized_footprint_collapsed(self):
        def sq(x0, y0, s):
            k = 1 / 111320.0
            return np.array([[x0, y0], [x0 + s * k, y0], [x0 + s * k, y0 + s * k], [x0, y0 + s * k], [x0, y0]])
        ll = np.concatenate([sq(0, 0, 3000), sq(0.1, 0.1, 20)])
        f = mapgeom.Features("buildings", np.array(["a", "b"]), np.array([3, 3], np.uint8), np.array([0, 1, 2]),
                             np.array([0, 1, 2]), np.array([0, 5, 10]), ll)
        g = mapgeom.drop_huge(f, 2.0e6)
        self.assertEqual(float(np.ptp(g.lonlat[0:5], 0).max()), 0.0)     # (no area: every reader leaves it out)
        self.assertTrue((np.ptp(g.lonlat[5:10], 0) > 0).all())
        self.assertGreater(float(np.ptp(f.lonlat[0:5], 0).max()), 0.0)  # (f itself unchanged)
        self.assertIs(mapgeom.drop_huge(g, 2.0e6), g)


class TextColTest(unittest.TestCase):
    """mapgeom.TextCol: a wide, mostly repeated text column as distinct values and row numbers reads as the array."""

    def setUp(self):
        vals = ["", "", '{"barrier": "fence"}', "", "Gr\u00fcne Gasse", "\U0001f3de park", '{"note": "%s"}' % ("x" * 900)]
        self.a = np.array([vals[i * i % 7] for i in range(200)])
        self.a.setflags(write=False)
        self.t = mapgeom.TextCol.of(self.a)
        self.assertIsInstance(self.t, mapgeom.TextCol)

    def same(self, x, y):
        self.assertIs(type(x), type(y))
        self.assertEqual((x.dtype, x.shape), (y.dtype, y.shape))
        if x.dtype.hasobject:
            self.assertEqual((x.tolist(), list(map(type, x.ravel()))), (y.tolist(), list(map(type, y.ravel()))))
        else:
            self.assertEqual(x.tobytes(), y.tobytes())

    def test_rows_and_whole(self):
        a, t = self.a, self.t
        for i in list(range(-200, 200)) + [np.int64(5), np.int32(6), np.uint8(7)]:
            self.same(t[i], a[i])
        for i in (200, -201):
            with self.assertRaises(IndexError):
                t[i]
        for i in (slice(None), slice(3, 90, 7), slice(5, 5), slice(None, None, -1), [4, 2, 2], np.array([1, 0, 199]),
                  np.arange(200) % 3 == 0, np.zeros(200, bool), np.zeros(0, np.int64), Ellipsis):
            self.same(t[i], a[i])
        self.same(np.asarray(t), a)
        self.assertFalse(np.asarray(t).flags.writeable)
        self.same(np.array(t), a)
        self.assertTrue(np.array(t).flags.writeable)
        self.same(np.asarray(t, object), a.astype(object))
        self.assertEqual((len(t), t.dtype, t.shape, t.size, t.nbytes, t.ndim, t.itemsize, t.flags.writeable),
                         (len(a), a.dtype, a.shape, a.size, a.nbytes, a.ndim, a.itemsize, a.flags.writeable))
        self.assertLess(t.held() * 2, a.nbytes)

    def test_used_as_the_array(self):
        a, t = self.a, self.t
        self.assertEqual(t.tolist(), a.tolist())
        self.assertEqual(list(map(type, t)), list(map(type, a)))
        self.assertEqual(list(t), list(a))
        self.assertEqual([bool(v) for v in t], [bool(v) for v in a])
        self.same(t.astype(str), a.astype(str))
        self.same(t.astype(object), a.astype(object))
        for other in ("", a, a[::-1], t, mapgeom.TextCol.of(a[::-1])):
            self.same(t == other, a == np.asarray(other))
            self.same(t != other, a != np.asarray(other))
            self.same(other == t, np.asarray(other) == a)
        self.assertIn("Gr\u00fcne Gasse", t)
        self.assertNotIn("nowhere", t)
        for fn in (np.char.lower, np.char.str_len, np.unique, np.argsort, lambda v: np.isin(v, ["", "x"]),
                   lambda v: np.concatenate([v, v]), lambda v: np.where(v == "", "none", v),
                   lambda v: np.char.find(v, "barrier"), np.ascontiguousarray, np.asanyarray):
            self.same(fn(t), fn(a))
        with self.assertRaises(ValueError):
            bool(t)
        with self.assertRaises(ValueError):
            bool(a)
        with self.assertRaises(TypeError):
            hash(t)
        with self.assertRaises(TypeError):
            t[0] = "x"
        self.assertFalse(hasattr(t, "nothing_of_an_array"))
        one = mapgeom.TextCol(("z",), np.zeros(1, np.int32), np.dtype("<U1"))
        self.assertEqual(bool(one), bool(np.array(["z"])))

    def test_copies_and_pickles(self):
        import copy
        import pickle
        for u in (copy.copy(self.t), copy.deepcopy(self.t), pickle.loads(pickle.dumps(self.t))):
            self.assertIsInstance(u, mapgeom.TextCol)
            self.same(np.asarray(u), self.a)

    def test_only_when_it_is_worth_it(self):
        distinct = np.array([f"name {i} {i * 7}" for i in range(100)])
        for a in (distinct, np.zeros(0, "<U9"), np.array("one"), np.arange(5), self.a.reshape(20, 10)):
            self.assertIs(mapgeom.TextCol.of(a), a)
        none = mapgeom.TextCol((), np.zeros(0, np.int32), np.dtype("<U9"))
        self.same(np.asarray(none), np.zeros(0, "<U9"))

    def layer(self, col, first=0):
        n = len(col)
        f = mapgeom.Features("infrastructure", np.array([f"{first + i:06d}" for i in range(n)]), np.full(n, 1, np.uint8),
                             np.arange(n + 1), np.arange(n + 1), np.arange(n + 1), np.zeros((n, 2)))
        f.attrs["tags"] = col
        return f

    def test_take_concat_and_arrays(self):
        keep = np.arange(200) % 4 == 1
        got, want = mapgeom.take(self.layer(self.t), keep), mapgeom.take(self.layer(self.a), keep)
        self.assertIsInstance(got.attrs["tags"], mapgeom.TextCol)
        self.same(np.asarray(got.attrs["tags"]), want.attrs["tags"])
        self.assertEqual(got.attrs["tags"].nbytes, want.attrs["tags"].nbytes)
        other = self.layer(np.array(["a", "b"]), 1000)
        self.same(mapgeom.concat(self.layer(self.t), other).attrs["tags"],
                  mapgeom.concat(self.layer(self.a), other).attrs["tags"])
        bare = self.layer(np.array(["a", "b"]), 1000)
        del bare.attrs["tags"]
        self.same(mapgeom.concat(self.layer(self.t), bare).attrs["tags"],
                  mapgeom.concat(self.layer(self.a), bare).attrs["tags"])
        back = mapgeom.Features.from_arrays("infrastructure", self.layer(self.t).to_arrays(""), "")
        self.assertIs(back.attrs["tags"], self.t)

class RowsNearTest(unittest.TestCase):
    def test_as_the_test_of_each_row(self):
        """rows_near: a box touching the padded edge to the last bit is in, an unknown (NaN) one too, in row order."""
        x0, y0, x1, y1 = box = (0.0, 0.0, 100.0, 50.0)
        p, inf = 30.0, np.inf
        b = np.array([[200.0, 0.0, 210.0, 5.0], [x1 + p, 0.0, 300.0, 5.0],
                      [np.nextafter(x1 + p, inf), 0.0, 300.0, 5.0],
                      [-50.0, 0.0, x0 - p, 5.0], [-50.0, 0.0, np.nextafter(x0 - p, -inf), 5.0], [0.0, y1 + p, 1.0, 90.0],
                      [0.0, -90.0, 1.0, y0 - p], [np.nan] * 4, [inf, inf, -inf, -inf], [1.0, 1.0, 2.0, 2.0],
                      [90.0, 40.0, 400.0, 400.0], [-400.0, -400.0, 5.0, 5.0], [0.0, 90.0, 1.0, 95.0],
                      [0.0, -95.0, 1.0, -90.0]])
        old = [i for i, r in enumerate(b) if not (r[2] < x0 - p or r[0] > x1 + p or r[3] < y0 - p or r[1] > y1 + p)]
        self.assertEqual(mapgeom.rows_near(b, box, p), old)
        self.assertEqual(old, [1, 3, 5, 6, 7, 9, 10, 11])
        self.assertEqual(mapgeom.rows_near(b, box, p, np.arange(len(b)) == 2), sorted(old + [2]))
        self.assertEqual(mapgeom.rows_near(np.zeros((0, 4)), box, p), [])


if __name__ == "__main__":
    unittest.main()
