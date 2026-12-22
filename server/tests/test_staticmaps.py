"""staticmaps: the species maps decoded once into the server's private cache folder, memory-mapped by every process;
a folder or file not the server user's own, a link, or no cache folder at all gives the plain decoded array."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import staticmaps  # noqa: E402


def _src(d, data=b"v1"):
    src = os.path.join(d, "map.bin")
    with open(src, "wb") as f:
        f.write(data)
    return src


class Decoder:
    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return np.arange(12, dtype=np.uint16).reshape(3, 4)


class MappedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)     # (Windows: a mapped file stays)
        self.d = self.tmp.name
        self.cache = os.path.join(self.d, "cache")
        os.mkdir(self.cache)
        p = mock.patch.object(staticmaps, "CACHE_DIR", self.cache)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def maps(self):
        return os.path.join(self.cache, staticmaps.SUB)

    def test_decoded_once_then_mapped(self):
        src, decode = _src(self.d), Decoder()
        a = staticmaps.mapped(src, decode)
        b = staticmaps.mapped(src, decode)
        self.assertEqual(decode.calls, 1, "decoded once, then read from the .npy")
        np.testing.assert_array_equal(a, decode())
        np.testing.assert_array_equal(b, a)
        self.assertEqual(b.dtype, np.uint16)
        self.assertFalse(b.flags.writeable, "read-only: the processes share its pages")
        _src(self.d, b"v2")
        staticmaps.mapped(src, decode)
        self.assertEqual(decode.calls, 3, "a changed file, decoded again (its own .npy)")
        names = os.listdir(self.maps())
        import hashlib
        self.assertIn(f"map.bin-{hashlib.sha256(b'v2').hexdigest()[:16]}.npy", names)
        # (the older version removed, unless still mapped: Windows, a and b here)
        self.assertIn(len([n for n in names if n.endswith(".npy")]), (1, 2) if os.name == "nt" else (1,))
        self.assertFalse([n for n in names if n.endswith(".tmp")], "no temporary file left")
        del a, b

    def test_in_the_cache_folder_not_the_temp_folder(self):
        staticmaps.mapped(_src(self.d), Decoder())
        self.assertTrue(os.listdir(self.maps()))
        with mock.patch.object(staticmaps, "CACHE_DIR", None):
            self.assertIsNone(staticmaps.folder())
            decode = Decoder()
            a = staticmaps.mapped(_src(self.d), decode)
            b = staticmaps.mapped(_src(self.d), decode)
            self.assertEqual(decode.calls, 2, "no cache folder: decoded each time, nothing written anywhere")
            self.assertTrue(a.flags.writeable and b.flags.writeable)

    @unittest.skipUnless(hasattr(os, "getuid"), "POSIX permissions")
    def test_folder_writable_by_others_refused(self):
        os.mkdir(self.maps(), 0o700)
        os.chmod(self.maps(), 0o777)
        decode = Decoder()
        a = staticmaps.mapped(_src(self.d), decode)
        self.assertTrue(a.flags.writeable, "the plain decoded array")
        self.assertEqual(os.listdir(self.maps()), [], "nothing written into it")

    @unittest.skipUnless(hasattr(os, "getuid"), "POSIX permissions")
    def test_entry_writable_by_others_refused(self):
        src, decode = _src(self.d), Decoder()
        staticmaps.mapped(src, decode)
        (npy,) = os.listdir(self.maps())
        os.chmod(os.path.join(self.maps(), npy), 0o666)
        a = staticmaps.mapped(src, decode)
        self.assertEqual(decode.calls, 2)
        self.assertTrue(a.flags.writeable, "not mapped: decoded")

    def test_folder_link_refused(self):
        target = os.path.join(self.d, "elsewhere")
        os.mkdir(target)
        try:
            os.symlink(target, self.maps(), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here (Windows without the privilege)")
        a = staticmaps.mapped(_src(self.d), Decoder())
        self.assertTrue(a.flags.writeable)
        self.assertEqual(os.listdir(target), [], "nothing written through the link")

    def test_planted_entry_link_not_followed(self):
        src = _src(self.d)
        import hashlib
        digest = hashlib.sha256(b"v1").hexdigest()[:16]
        os.mkdir(self.maps(), 0o700)
        planted = os.path.join(self.d, "planted.npy")
        np.save(planted, np.full((3, 4), 7, np.uint16))
        try:
            os.symlink(planted, os.path.join(self.maps(), f"map.bin-{digest}.npy"))
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here (Windows without the privilege)")
        a = staticmaps.mapped(src, Decoder())
        np.testing.assert_array_equal(a, Decoder()(), "the real map, not the planted one")

    def test_temporary_file_created_exclusively(self):
        src, decode = _src(self.d), Decoder()
        os.mkdir(self.maps(), 0o700)
        flags = []
        real = os.open

        def spy(path, fl, *a, **k):
            if str(path).endswith(".tmp"):
                flags.append(fl)
            return real(path, fl, *a, **k)
        with mock.patch.object(staticmaps.os, "open", spy):
            staticmaps.mapped(src, decode)
        self.assertEqual(len(flags), 1)
        self.assertTrue(flags[0] & os.O_EXCL and flags[0] & os.O_CREAT)

    def test_object_array_refused(self):
        src = _src(self.d)
        import hashlib
        digest = hashlib.sha256(b"v1").hexdigest()[:16]
        os.mkdir(self.maps(), 0o700)
        np.save(os.path.join(self.maps(), f"map.bin-{digest}.npy"), np.array([{"x": 1}], dtype=object),
                allow_pickle=True)
        a = staticmaps.mapped(src, Decoder())
        np.testing.assert_array_equal(a, Decoder()(), "never unpickled: decoded instead")

    def test_folder_not_writable_decodes(self):
        blocker = os.path.join(self.d, "file")
        with open(blocker, "wb") as f:
            f.write(b"")
        with mock.patch.object(staticmaps, "CACHE_DIR", blocker):
            a = staticmaps.mapped(_src(self.d), lambda: np.ones(3, np.uint8))
        np.testing.assert_array_equal(a, np.ones(3, np.uint8))

    def test_species_maps_values_unchanged(self):
        import ecoregion
        import leaftype
        import treegenus
        la, lo = np.array([52.0, 62.0, 43.3, -33.9]), np.array([20.0, 26.0, 17.0, 151.2])

        def fresh():
            leaftype._grids.clear()
            ecoregion._grid = None
            treegenus._data = None
        fresh()
        mapped = (leaftype._bilinear(la, lo, 0), ecoregion.eco_many(la, lo), treegenus.shares(la, lo))
        self.assertTrue(os.listdir(self.maps()), "the species maps went through the cache folder")
        with mock.patch.object(staticmaps, "CACHE_DIR", None):
            fresh()
            plain = (leaftype._bilinear(la, lo, 0), ecoregion.eco_many(la, lo), treegenus.shares(la, lo))
        fresh()
        for x, y in zip(mapped, plain):
            np.testing.assert_array_equal(np.asarray(x), np.asarray(y))


class PngTest(unittest.TestCase):
    """decode_png: the header's format, size and mode checked before a pixel is decoded (Codex r1 P3 on #1545)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def save(self, a, mode, fmt="PNG"):
        from PIL import Image
        p = os.path.join(self.tmp.name, "m." + fmt.lower())
        Image.fromarray(a, mode).save(p, fmt)
        return p

    def test_expected_header_decoded(self):
        p = self.save(np.dstack([np.full((3, 4), 7, np.uint8), np.full((3, 4), 9, np.uint8)]), "LA")
        a = staticmaps.decode_png(p, (4, 3), "LA", np.uint8)
        self.assertEqual((a.shape, a.dtype, int(a[0, 0, 0]), int(a[0, 0, 1])), ((3, 4, 2), np.uint8, 7, 9))

    def test_wrong_header_refused_before_decode(self):
        from PIL import ImageFile
        cases = ((self.save(np.zeros((3, 5), np.uint8), "L"), "size"),
                 (self.save(np.zeros((3, 4), np.uint8), "L"), "mode"),
                 (self.save(np.zeros((3, 4, 3), np.uint8), "RGB", "BMP"), "format"))
        for p, why in cases:
            with self.subTest(why), \
                    mock.patch.object(ImageFile.ImageFile, "load", side_effect=AssertionError("decoded")):
                with self.assertRaises(ValueError):
                    staticmaps.decode_png(p, (4, 3), "LA", np.uint8)

    def test_points(self):
        lat, lon = staticmaps.points([1, 2], (3.0, 4.0))
        self.assertEqual((lat.dtype, lon.dtype, lat.shape), (np.float64, np.float64, (2,)))
        with self.assertRaises(ValueError):
            staticmaps.points([1.0, 2.0], [3.0])

    def test_expect(self):
        staticmaps.expect(np.zeros((2, 3), np.uint16), (2, 3), np.uint16, "x")
        for a in (np.zeros((3, 2), np.uint16), np.zeros((2, 3), np.int16)):
            with self.assertRaises(ValueError):
                staticmaps.expect(a, (2, 3), np.uint16, "x")


class CheckTest(unittest.TestCase):
    """The owner and mode rule itself (the POSIX tests above run it for real; this one anywhere)."""

    def test_rule(self):
        import stat
        from types import SimpleNamespace as St
        with mock.patch.object(staticmaps, "_POSIX", True), \
                mock.patch.object(staticmaps.os, "getuid", lambda: 1000, create=True):
            staticmaps._check(St(st_mode=stat.S_IFDIR | 0o700, st_uid=1000), "dir")
            staticmaps._check(St(st_mode=stat.S_IFREG | 0o644, st_uid=1000), "file")
            for st, kind in ((St(st_mode=stat.S_IFDIR | 0o700, st_uid=0), "dir"),           # another user's
                             (St(st_mode=stat.S_IFDIR | 0o770, st_uid=1000), "dir"),        # group-writable
                             (St(st_mode=stat.S_IFREG | 0o646, st_uid=1000), "file"),       # world-writable
                             (St(st_mode=stat.S_IFLNK | 0o777, st_uid=1000), "file"),       # a link
                             (St(st_mode=stat.S_IFREG | 0o600, st_uid=1000), "dir")):       # not a folder
                with self.assertRaises(staticmaps.Unsafe):
                    staticmaps._check(st, kind)


class ForestMapTest(unittest.TestCase):
    """Trees now read the forest type map. Its loader is part of the vegetation tile code key."""

    def test_forest_map_in_code_key(self):
        import revisit
        closure = revisit.source_closure(str(Path(__file__).resolve().parents[1]))
        for name in ("staticmaps.py", "leaftype.py", "treegenus.py"):
            self.assertIn(name, closure)
        self.assertNotIn("ecoregion.py", closure)

    def test_worker_shares_the_map_folder(self):
        import blockworker
        import revisit
        with tempfile.TemporaryDirectory() as d, mock.patch.object(staticmaps, "CACHE_DIR", None), \
                mock.patch.object(revisit, "CACHE_DIR", None):
            blockworker._State(d, offline=True, roads=False, grading=False, road_widths=False, surface=False,
                               airports=False)
            self.assertEqual(staticmaps.folder(), os.path.join(d, staticmaps.SUB))


if __name__ == "__main__":
    unittest.main()
