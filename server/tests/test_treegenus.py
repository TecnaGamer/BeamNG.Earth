"""treegenus.py: Europe's tree genera (ForestPaths' European Tree Genus Map 2020) and their part in the leaf type;
the shipped archive read without pickles, its layout checked."""
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import leaftype as lt  # noqa: E402
import treegenus as tg  # noqa: E402


class TreeGenusTest(unittest.TestCase):
    def test_places(self):
        s = tg.shares(np.array([53.665, 49.15, 62.0, 47.9]), np.array([17.895, 22.48, 26.0, 8.2]))
        self.assertGreater(s[0, tg.PINUS], 0.7, "Bory Tucholskie's pines")
        self.assertGreater(s[1, tg.FAGUS], 0.4, "the Bieszczady's beeches")
        self.assertGreater(s[2, tg.PINUS] + s[2, tg.PICEA], 0.6, "Finland")
        self.assertGreater(s[3, tg.PICEA], 0.3, "the Black Forest's spruces")
        np.testing.assert_allclose(s.sum(axis=1), 1.0, atol=1e-9)

    def test_outside_europe(self):
        s = tg.shares(np.array([40.0, -3.0]), np.array([-100.0, -60.0]))
        self.assertTrue(np.isnan(s).all())

    def test_mixed_into_the_leaf_type(self):
        """(39) half the genus map's, half the leaf type map's; England's woods no longer three-fifths conifers (the
        inventory: a third)."""
        la, lo = np.array([50.87, 51.8]), np.array([-1.6, -2.55])
        m, g = lt._bilinear(la, lo, 0), tg.conifer_share(la, lo)
        np.testing.assert_allclose(lt.conifer_share(la, lo), 0.5 * m + 0.5 * g, atol=1e-9)
        self.assertLess(float(np.mean(lt.conifer_share(la, lo))), float(np.mean(m)))

    def test_grid_points_flattened(self):
        """A 2-D grid of points: one row of shares per point, as the flat list gives."""
        la, lo = np.array([[53.665, 49.15], [62.0, 47.9]]), np.array([[17.895, 22.48], [26.0, 8.2]])
        np.testing.assert_array_equal(tg.shares(la, lo), tg.shares(la.ravel(), lo.ravel()))


class HardeningTest(unittest.TestCase):
    """(Codex r1 P3 on #1545) the archive is read with allow_pickle=False said outright; an object array, another
    layout or a missing file is an error (never unpickled, never a silent "no say" over Europe); points of different
    lengths refused."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = tg._data

        def restore():
            tg._data = saved
        self.addCleanup(restore)
        tg._data = None

    def npz(self, **arrays):
        p = os.path.join(self.tmp.name, "genus.npz")
        np.savez(p, **arrays)            # (np.savez pickles object arrays: what a planted file could hold)
        return p

    def load(self, p):
        tg._data = None
        with mock.patch.object(tg, "PATH", p):
            return tg.shares(np.array([50.0]), np.array([10.0]))

    def good(self, **over):
        d = dict(counts=np.zeros(tg.SHAPE, np.uint16), north=72.0, west=-32.0, res=0.05, level=2)
        d.update(over)
        return d

    def test_explicit_allow_pickle_false(self):
        calls = []
        real = np.load

        def spy(*a, **k):
            calls.append(k.get("allow_pickle", "unset"))
            return real(*a, **k)
        with mock.patch.object(tg.np, "load", spy):
            self.load(self.npz(**self.good()))
        self.assertTrue(calls)
        self.assertEqual(set(calls), {False})

    def test_object_array_refused(self):
        p = self.npz(**self.good(counts=np.array([{"x": 1}], dtype=object)))
        with mock.patch("pickle.loads", side_effect=AssertionError("unpickled")):
            with self.assertRaises(ValueError):
                self.load(p)

    def test_other_layouts_refused(self):
        for why, over in (("shape", dict(counts=np.zeros((7, 10, 10), np.uint16))),
                          ("dtype", dict(counts=np.zeros(tg.SHAPE, np.float32))),
                          ("corner", dict(north=71.0)), ("res", dict(res=0.1)),
                          ("not a number", dict(west=np.array(["x"]))), ("an array", dict(res=np.zeros(3)))):
            with self.subTest(why):
                with self.assertRaises(ValueError):
                    self.load(self.npz(**self.good(**over)))
        d = self.good()
        del d["counts"]
        with self.assertRaises(ValueError):
            self.load(self.npz(**d))

    def test_good_layout_loads(self):
        s = self.load(self.npz(**self.good()))
        self.assertTrue(np.isnan(s).all(), "no trees counted: no say")

    def test_missing_file_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            self.load(os.path.join(self.tmp.name, "none.npz"))

    def raw_npz(self, members):
        """An npz written member by member: each (shape, dtype descr, payload bytes), so a header may declare more
        than the member holds."""
        import io
        import zipfile
        p = os.path.join(self.tmp.name, "raw.npz")
        with zipfile.ZipFile(p, "w") as zf:
            for key, (shape, descr, payload) in members.items():
                b = io.BytesIO()
                np.lib.format.write_array_header_1_0(b, {"descr": descr, "fortran_order": False, "shape": shape})
                zf.writestr(key + ".npy", b.getvalue() + payload)
        return p

    def test_oversized_header_refused_before_allocation(self):
        """(Codex r1 P2 on slice A) a counts member declaring ten times the resolution (7, 9000, 15600: 1.97 GB) is
        refused on its header; no member is materialised."""
        scalar = ((), "<f8", np.float64(0).tobytes())
        p = self.raw_npz({"counts": ((7, 9000, 15600), "<u2", b"\0" * 64),
                          "north": ((), "<f8", np.float64(72.0).tobytes()),
                          "west": ((), "<f8", np.float64(-32.0).tobytes()),
                          "res": ((), "<f8", np.float64(0.05).tobytes()), "level": scalar})
        with mock.patch.object(np.lib.format, "read_array", side_effect=AssertionError("materialised")):
            with self.assertRaises(ValueError):
                self.load(p)

    def test_layout_read_without_the_counts(self):
        """The layout check reads the counts' header only: the counts themselves are decoded once, for the cache."""
        shapes = []
        real = np.lib.format.read_array

        def spy(*a, **k):
            r = real(*a, **k)
            shapes.append(r.shape)
            return r
        p = self.npz(**self.good())
        with mock.patch.object(np.lib.format, "read_array", spy):
            tg._read_layout(p)
        self.assertNotIn(tg.SHAPE, shapes)

    def test_not_a_zip_refused(self):
        p = os.path.join(self.tmp.name, "junk.npz")
        with open(p, "wb") as f:
            f.write(b"not a zip")
        with self.assertRaises(ValueError):
            self.load(p)

    def test_points_of_different_lengths_refused(self):
        with self.assertRaises(ValueError):
            tg.shares(np.array([50.0, 51.0]), np.array([10.0]))


if __name__ == "__main__":
    unittest.main()
