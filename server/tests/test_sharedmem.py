"""Arrays the server's processes hold once between them (sharedmem.py): the same bytes, read only, in every process."""
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sharedmem

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(sharedmem.ON, "Windows only")
class SharedMem(unittest.TestCase):
    def name(self):
        return "test|%d|%s" % (os.getpid(), self.id())

    def test_made_once_and_read_only(self):
        want = np.arange(40000, dtype=np.uint8)
        made = []

        def make():
            made.append(1)
            return want
        a = sharedmem.take(self.name(), want.nbytes, make)
        b = sharedmem.take(self.name(), want.nbytes, make)
        self.assertEqual(len(made), 1)
        for x in (a, b):
            np.testing.assert_array_equal(x, want)
            self.assertFalse(x.flags.writeable)
        code = ("import sys;sys.path.insert(0,%r);import sharedmem;a=sharedmem.take(%r,%d,lambda:None);"
                "print(None if a is None else int(a.astype(int).sum()))" % (HERE, self.name(), want.nbytes))
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), str(int(want.astype(int).sum())), out.stderr)
        del a, b, x                     # (the last one let go: the block is gone, made again)
        self.assertIsNotNone(sharedmem.take(self.name(), want.nbytes, make))
        self.assertEqual(len(made), 2)

    def test_what_cannot_be_shared(self):
        self.assertIsNone(sharedmem.take(self.name(), 100, lambda: self.fail("too small to ask")))
        self.assertIsNone(sharedmem.take(self.name(), 40000, lambda: None))
        self.assertIsNone(sharedmem.take(self.name(), 40000, lambda: bytes(5)))
        self.assertIsNotNone(sharedmem.take(self.name(), 40000, lambda: bytes(40000)), "a failed one leaves no mark")

    def test_a_changed_file_has_another_name(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a")
            with open(p, "wb") as f:
                f.write(b"1")
            one = sharedmem.file_name(p)
            with open(p, "wb") as f:
                f.write(b"22")
            self.assertNotEqual(sharedmem.file_name(p), one)

    def test_the_mirrors_tiles_are_one_copy(self):
        """Dem: a tile written to the mirror and read again are the same shared bytes; a damaged file is no tile."""
        import dem
        with tempfile.TemporaryDirectory() as d:
            h = np.random.default_rng(3).random((dem.TILE, dem.TILE), np.float32) * 900
            D = dem.Dem.__new__(dem.Dem)
            D._mirror_path = lambda key: os.path.join(d, "t.f32z")
            D._count = lambda *_: None
            with unittest.mock.patch.object(dem.Dem, "_mirror_written", -1e18):
                put = D._mirror_put((14, 1, 2), h)
            found = sharedmem.stats["found"]
            got = D._mirror_get((14, 1, 2))
            self.assertEqual(sharedmem.stats["found"], found + 1)
            for a in (put, got):
                np.testing.assert_array_equal(a, h)
                self.assertFalse(a.flags.writeable)
            with unittest.mock.patch.object(sharedmem, "ON", False):
                np.testing.assert_array_equal(D._mirror_get((14, 1, 2)), h)
            with open(os.path.join(d, "t.f32z"), "wb") as f:
                f.write(b"not a tile")
            self.assertIsNone(D._mirror_get((14, 1, 2)))


if __name__ == "__main__":
    unittest.main()
