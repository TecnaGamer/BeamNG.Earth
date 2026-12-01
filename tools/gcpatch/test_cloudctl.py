#!/usr/bin/env python3
"""Offline cloudctl checks. BeamNG executables are opened read-only.

Set BNGE_CLOUDCTL_TEST to the test_cloudctl executable made by build.sh.
Override the Steam paths with BNGE_GAME_BIN and BNGE_GAME_WIN_EXE when needed.
"""
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import enginepatch as ep
import enginepatch_cloudctl as cc

HERE = Path(__file__).resolve().parent
STEAM = Path.home() / ".local/share/Steam/steamapps/common/BeamNG.drive"
WINDOWS = Path(os.environ.get("BNGE_GAME_WIN_EXE", STEAM / "Bin64/BeamNG.drive.x64.exe"))
LINUX = Path(os.environ.get("BNGE_GAME_BIN", STEAM / "BinLinux/BeamNG.drive.x64"))
HARNESS = Path(os.environ.get("BNGE_CLOUDCTL_TEST", HERE / "build/test_cloudctl"))


class PeFile:
    def __init__(self, path):
        self.data = path.read_bytes()
        pe, = struct.unpack_from("<I", self.data, 0x3c)
        self.base, = struct.unpack_from("<Q", self.data, pe + 48)
        opt, = struct.unpack_from("<H", self.data, pe + 20)
        self.sections = ep.pe_sections(lambda a, n: self.data[:n], self.base)
        self.extents = [struct.unpack_from("<IIII", self.data, pe + 24 + opt + 40 * i + 8)
                        for i in range(len(self.sections))]

    def read(self, addr, size):
        for vsize, rva, rsize, start in self.extents:
            ofs = addr - self.base - rva
            if 0 <= ofs and ofs + size <= vsize:
                return self.data[start + ofs:start + min(rsize, ofs + size)].ljust(size, b"\0")
        raise OSError(f"{addr:#x} is outside the image")

    def section(self, name):
        _, rva, size, _ = next(s for s in self.sections if s[0] == name)
        addr = self.base + rva
        return addr, self.read(addr, size)


@unittest.skipUnless(WINDOWS.is_file(), "needs the Windows BeamNG executable")
class WindowsSignatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pe = PeFile(WINDOWS)

    def test_reference(self):
        pe = self.pe
        layer, layer_id, hits = cc.locate(pe.read, pe.base, pe.sections)
        expected = (0x89fc20, 0x8a14d0, 0x89e440, 0x89e1d0, 0x3d5530, 0x3d5c40)
        self.assertEqual(tuple(hits.values()), tuple(pe.base + v for v in expected))
        self.assertEqual((layer - pe.base, layer_id - pe.base), (0x2ca1228, 0x2797870))
        for name, addr in hits.items():
            print(f"Windows {name}: 1 match at {addr:#x}")

    def test_primary_vtable(self):
        pe = self.pe
        data_base, data = pe.section(".data")
        name = b".?AVCloudLayer@engine@@\0"
        at = data.index(name)
        type_rva = data_base + at - 16 - pe.base
        ro_base, ro = pe.section(".rdata")
        targets = []
        needle = struct.pack("<I", type_rva)
        for m in re.finditer(re.escape(needle), ro):
            locator = ro_base + m.start() - 12
            for p in re.finditer(re.escape(struct.pack("<Q", locator)), ro):
                vt = ro_base + p.end()
                if cc.primary_vtable(pe.read, pe.base, pe.sections, vt):
                    targets.append(vt)
        self.assertEqual(len(targets), 1, targets)
        print(f"Windows CloudLayer primary vtable: {targets[0]:#x}")

    def test_reject_changed_or_duplicate(self):
        pe = self.pe
        va, code = pe.section(".text")
        first = next(iter(cc.SIGNATURES.values())).search(code)
        for mode in ("flip", "dup"):
            with self.subTest(mode=mode):
                altered = bytearray(code)
                if mode == "flip":
                    altered[first.start()] ^= 1
                else:
                    altered[:len(first[0])] = first[0]
                def read(addr, n):
                    return altered if addr == va and n == len(code) else pe.read(addr, n)
                with self.assertRaisesRegex(ValueError, "0 matches" if mode == "flip" else "2 matches"):
                    cc.locate(read, pe.base, pe.sections)


@unittest.skipUnless(LINUX.is_file() and HARNESS.is_file(), "needs the Linux executable and build.sh's test_cloudctl")
class LinuxSignatures(unittest.TestCase):
    def test_linux_signatures(self):
        for mode, wanted in (("ok", "singleton 0x515a110 id 0x4e840f0"), ("flip", "0 matches"), ("dup", "2 matches")):
            with self.subTest(mode=mode):
                out = subprocess.check_output([str(HARNESS), str(LINUX), mode], text=True)
                self.assertIn(wanted, out)
                if mode == "ok":
                    self.assertEqual(out.count("1 match at"), 5)
                print(out.rstrip())


def record(mask=31, values=(5, 60, 1, 50, -0.5, -0.5)):
    return cc.RECORD.pack(b"BNC1", mask, *values)


class ControlParser(unittest.TestCase):
    def test_malformed(self):
        data = record()
        for i in range(32):
            with self.subTest(length=i):
                self.assertIsNone(cc.parse_ctl(data[:i]))
        for bad in (data + b"\0", b"BNC2" + data[4:], record(0), record(32), record(0xffffffff)):
            self.assertIsNone(cc.parse_ctl(bad))

    def test_nonfinite(self):
        for i in range(6):
            for v in (float("nan"), float("inf"), float("-inf")):
                values = [1.] * 6
                values[i] = v
                with self.subTest(field=i, value=v):
                    self.assertIsNone(cc.parse_ctl(record(1, values)))

    def test_clamps(self):
        for amount, expect in ((-3e38, (0.5, 10, 0, 10, -8, -8)),
                               (3e38, (12, 120, 2, 400, 8, 8)),
                               (1.5, (1.5, 10, 1.5, 10, 1.5, 1.5))):
            mask, data = cc.parse_ctl(record(values=(amount,) * 6))
            self.assertEqual(mask, 31)
            self.assertEqual(struct.unpack("<6f", b"".join(data)), expect)

    def test_control_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / cc.CTL_FILE
            self.assertIsNone(cc.read_ctl(path))
            path.write_bytes(record())
            self.assertEqual(cc.read_ctl(path), cc.parse_ctl(record()))
            path.write_bytes(record() + bytes(4096))
            self.assertIsNone(cc.read_ctl(path))
            path.unlink()
            if hasattr(os, "mkfifo"):
                os.mkfifo(path)
                self.assertIsNone(cc.read_ctl(path))
                path.unlink()
                path.symlink_to("missing")
                self.assertIsNone(cc.read_ctl(path))


class Memory:
    def __init__(self):
        self.data = bytearray(0x1000)
        self.writes = []
        self.fail = False
        self.change_id_after_write = False

    def read(self, addr, n):
        return self.data[addr:addr + n]

    def put(self, addr, fmt, value):
        struct.pack_into("<" + fmt, self.data, addr, value)

    def write(self, addr, data):
        assert addr % 4 == 0 and len(data) == 4
        self.writes.append((addr, data))
        self.data[addr:addr + 4] = data
        if self.change_id_after_write:
            self.put(0x18, "I", 43)
        if self.fail:
            raise OSError("mock WPM failed after copying")


class WindowsWatcher(unittest.TestCase):
    def setUp(self):
        self.p = Memory()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name) / "temp"
        self.temp.mkdir()
        self.cloud = cc.CloudCtlWin(self.p, temp.name, lambda msg: None)
        self.cloud.layer, self.cloud.layer_id, self.cloud.vtable = 0x10, 0x18, 0x60
        self.p.put(0x10, "Q", 0x200)
        self.p.put(0x18, "I", 42)
        self.p.put(0x200, "Q", 0x60)
        self.p.put(0x2a0, "I", 42)
        self.p.put(0x620, "Q", 0x900)
        for i, off in enumerate(cc.OFFSETS):
            self.p.put(0x200 + off, "f", i + 1)
        self.wanted = cc.parse_ctl(record(3))

    def test_apply_and_restore(self):
        self.assertIn("applied", self.cloud.update(self.wanted))
        self.assertEqual(len(self.p.writes), 2)
        self.cloud.update(self.wanted)
        self.assertEqual(len(self.p.writes), 2)
        self.assertIn("restored", self.cloud.update(None))
        self.assertEqual([p[0] for p in self.p.writes], [0x658, 0x664, 0x658, 0x664])
        self.assertEqual(struct.unpack("<f", self.p.read(0x658, 4)), (1.,))

    def test_vtable_and_id(self):
        self.p.put(0x200, "Q", 0x68)
        self.cloud.update(self.wanted)
        self.p.put(0x200, "Q", 0x60)
        self.p.put(0x18, "I", 43)
        self.cloud.update(self.wanted)
        self.assertEqual(self.p.writes, [])

    def test_replaced_layer(self):
        self.cloud.update(self.wanted)
        self.p.put(0x18, "I", 43)
        self.p.put(0x2a0, "I", 43)
        self.p.put(0x658, "f", 7.)
        self.cloud.update(None)
        self.assertEqual(len(self.p.writes), 2)
        self.assertEqual(struct.unpack("<f", self.p.read(0x658, 4)), (7.,))

    def test_changed_during_write(self):
        self.p.change_id_after_write = True
        self.assertIn("changed after", self.cloud.update(self.wanted))
        self.assertEqual(len(self.p.writes), 1)
        self.assertEqual(len(self.cloud.saved), 1)

    def test_partial_write_restore(self):
        self.p.fail = True
        with self.assertRaises(OSError):
            self.cloud.update(self.wanted)
        self.p.fail = False
        self.assertIn("restored", self.cloud.update(None))
        self.assertEqual(struct.unpack("<f", self.p.read(0x658, 4)), (1.,))

    def test_flag_or_file_removal(self):
        path = self.temp / cc.CTL_FILE
        path.write_bytes(record(3))
        self.cloud.tick(False)
        self.assertEqual(len(self.p.writes), 0)
        self.cloud.tick(True)
        self.assertEqual(len(self.p.writes), 2)
        path.unlink()
        self.cloud.tick(True)
        self.assertEqual(len(self.p.writes), 4)
        path.write_bytes(record(3))
        self.cloud.tick(True)
        self.cloud.tick(False)
        self.assertEqual(len(self.p.writes), 8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
