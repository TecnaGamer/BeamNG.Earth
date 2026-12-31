"""Arrays the server's processes hold once between them (sharedmem.py): the same bytes, read only, in every process."""
import os
import subprocess
import sys
import tempfile
import time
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
            with open(p, "rb") as f:
                one = sharedmem.file_name(p, f)
            with open(p, "wb") as f:
                f.write(b"22")
            with open(p, "rb") as f:
                self.assertNotEqual(sharedmem.file_name(p, f), one)

    def mirror(self, d):
        """(a Dem whose one mirror tile is d's file, its path, write(path, a, t): a version of it from another process)"""
        import dem
        p = os.path.join(d, "t.f32z")
        D = dem.Dem.__new__(dem.Dem)
        D._mirror_path = lambda key: p
        D._count = lambda *_: None

        def write(path, a, t):
            with open(path + ".tmp", "wb") as f:
                f.write(dem.fast._ef.f32_pack(a.ravel()))
            os.utime(path + ".tmp", (t, t))
            os.replace(path + ".tmp", path)
        return D, p, write

    def test_a_file_replaced_before_its_read(self):
        """The mirror's file replaced between the look at it and the read: the older version's block does not hold the
        newer one's tile."""
        import dem
        old, new = (np.full((dem.TILE, dem.TILE), v, np.float32) for v in (1.0, 2.0))
        take = sharedmem.take
        with tempfile.TemporaryDirectory() as d:
            D, p, write = self.mirror(d)
            spare = os.path.join(d, "spare")
            t0 = int(time.time()) - 100

            def replaced_then_take(name, nbytes, make):
                try:
                    os.replace(p, spare)
                    write(p, new, t0 + 50)
                except PermissionError:         # (held open by its reader: Windows does not replace it)
                    pass
                return take(name, nbytes, make)
            write(p, old, t0)
            with unittest.mock.patch.object(sharedmem, "take", replaced_then_take):
                first = D._mirror_get((14, 1, 2))
            if os.path.exists(spare):
                os.replace(spare, p)            # (the older version again, its time and size kept)
            np.testing.assert_array_equal(D._mirror_get((14, 1, 2)), old)
            del first

    def test_a_file_replaced_after_its_write(self):
        """Another process's newer version right after this one's write: its block does not hold this one's tile."""
        import dem
        old, new = (np.full((dem.TILE, dem.TILE), v, np.float32) for v in (1.0, 2.0))
        replace = dem.staging.replace_cached
        with tempfile.TemporaryDirectory() as d:
            D, p, write = self.mirror(d)

            def replace_then_other(tmp, path):
                replace(tmp, path)
                write(path, new, int(time.time()) - 30)
            with unittest.mock.patch.object(dem.Dem, "_mirror_written", -1e18), \
                    unittest.mock.patch.object(dem.staging, "replace_cached", replace_then_other):
                put = D._mirror_put((14, 1, 2), old)
            self.assertIsNotNone(put)
            np.testing.assert_array_equal(D._mirror_get((14, 1, 2)), new)
            del put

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


class OnlyOnX86(unittest.TestCase):
    """The mark after the bytes needs x86's order of stores: on for Windows on an x86-64 CPU alone."""

    def on(self, native=0x8664, platform="win32", **env):
        env = {"PROCESSOR_ARCHITECTURE": "AMD64", "PROCESSOR_IDENTIFIER": "Intel64 Family 6 Model 158", **env}
        with unittest.mock.patch.dict(os.environ, env, clear=True), \
                unittest.mock.patch.object(sys, "platform", platform), \
                unittest.mock.patch.object(sharedmem, "_native_machine", lambda: native):
            return sharedmem._on()

    def test_x64_windows(self):
        self.assertTrue(self.on())
        self.assertTrue(self.on(PROCESSOR_IDENTIFIER="AMD64 Family 25 Model 97 Stepping 2, AuthenticAMD"))
        self.assertFalse(self.on(BNGE_SHAREDMEM="0"))
        self.assertFalse(self.on(platform="linux"))

    def test_arm_is_off(self):
        """An ARM machine's own Python, and an x64 one emulated there (AMD64 in its environment): off when any of the
        three says ARM, and when the system does not answer."""
        self.assertFalse(self.on(native=0xAA64, PROCESSOR_ARCHITECTURE="ARM64"))
        self.assertFalse(self.on(native=0xAA64))
        self.assertFalse(self.on(PROCESSOR_IDENTIFIER="ARMv8 (64-bit) Family 8 Model 1"))
        self.assertFalse(self.on(native=None))

    def test_the_start_asks_no_wmi(self):
        """platform.machine() is a WMI query from Python 3.12 on: not at this module's import."""
        code = ("import sys;sys.path.insert(0,%r);import numpy,platform;platform.uname=platform.machine=None;"
                "sys.platform='win32';import sharedmem;print('made')" % HERE)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "made", out.stderr)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_this_machine_answers(self):
        self.assertIn(sharedmem._native_machine(), (0x8664, 0xAA64))


def open_block(folder):
    """sharedmem._open for a test's processes: the real one on Windows; elsewhere a file in folder in its place (it
    has the block's zeros at first and its one content for all processes, all that take() builds on)."""
    if sys.platform == "win32":
        return sharedmem._open

    def opened(name, nbytes):
        import hashlib
        import mmap
        at = -(-nbytes // sharedmem._PAD) * sharedmem._PAD
        fd = os.open(os.path.join(folder, hashlib.sha1(name.encode()).hexdigest()), os.O_RDWR | os.O_CREAT)
        try:
            os.ftruncate(fd, at + sharedmem._PAD)
            return mmap.mmap(fd, at + sharedmem._PAD), at
        finally:
            os.close(fd)
    return opened


class HalfFilled:
    """A filler's mapping that gets half of the bytes, says so and waits to be killed; other writes go through."""

    def __init__(self, mm, nbytes):
        self.mm, self.nbytes = mm, nbytes

    def __getitem__(self, k):
        return self.mm[k]

    def __setitem__(self, k, v):
        if len(v) != self.nbytes:
            self.mm[k] = v
            return
        half = self.nbytes // 2
        self.mm[:half] = v[:half]
        print("half", flush=True)
        time.sleep(60)


def fill_half(name, nbytes, folder):
    """(a child process of test_a_filler_killed_half_way)"""
    real = open_block(folder)

    def opened(name, nbytes):
        mm, at = real(name, nbytes)
        return HalfFilled(mm, nbytes), at
    sharedmem.ON, sharedmem._open = True, opened
    sharedmem.take(name, nbytes, lambda: b"\xff" * nbytes)


class NotAllThere(unittest.TestCase):
    """A block that was never finished, or that cannot be had: the right bytes all the same."""

    @unittest.skipIf(sys.platform == "win32" and not sharedmem.ON, "no shared blocks on this Windows machine")
    def test_a_filler_killed_half_way(self):
        want = np.random.default_rng(5).integers(0, 255, 40000, np.uint8)
        name = "test|%d|%s" % (os.getpid(), self.id())
        with tempfile.TemporaryDirectory() as d:
            opened = open_block(d)
            held = opened(name, want.nbytes)        # (another process has it open: it outlives its filler)
            code = ("import sys;sys.path[:0]=[%r,%r];import test_sharedmem as t;t.fill_half(%r,%d,%r)"
                    % (HERE, os.path.dirname(os.path.abspath(__file__)), name, want.nbytes, d))
            p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(p.stdout.readline().strip(), "half")
            finally:
                p.kill()
                p.communicate(timeout=60)
            self.assertEqual(held[0][:4], b"\xff" * 4, "the filler had begun")
            made = []

            def make():
                made.append(1)
                return want
            with unittest.mock.patch.object(sharedmem, "ON", True), \
                    unittest.mock.patch.object(sharedmem, "_open", opened):
                a = sharedmem.take(name, want.nbytes, make)
                np.testing.assert_array_equal(a, want)
                b = sharedmem.take(name, want.nbytes, make)
                np.testing.assert_array_equal(b, want)
            self.assertEqual(len(made), 1)
            del a, b
            held[0].close()

    def test_no_memory_for_a_block(self):
        """mmap refuses: take() is None, and the mirror's tile is read into the process's own copy."""
        import dem
        h = np.random.default_rng(3).random((dem.TILE, dem.TILE), np.float32) * 900
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(sharedmem, "ON", True), \
                unittest.mock.patch("mmap.mmap", side_effect=OSError(1455, "the paging file is too small")):
            failed = sharedmem.stats["failed"]
            self.assertIsNone(sharedmem.take("test", 40000, lambda: self.fail("no block to fill")))
            self.assertEqual(sharedmem.stats["failed"], failed + 1)
            p = os.path.join(d, "t.f32z")
            with open(p, "wb") as f:
                f.write(dem.fast._ef.f32_pack(h.ravel()))
            D = dem.Dem.__new__(dem.Dem)
            D._mirror_path = lambda key: p
            D._count = lambda *_: None
            with unittest.mock.patch.object(dem, "MIRROR_ZSTD", True):
                np.testing.assert_array_equal(D._mirror_get((14, 1, 2)), h)
                with unittest.mock.patch.object(dem.Dem, "_mirror_written", -1e18):
                    np.testing.assert_array_equal(D._mirror_put((14, 1, 2), h), h)
            self.assertGreaterEqual(sharedmem.stats["failed"], failed + 3)


if __name__ == "__main__":
    unittest.main()
