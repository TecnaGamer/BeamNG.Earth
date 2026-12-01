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


class NoWait(__import__("threading").Event):
    """A stop event whose waits return at once (no real sleeps in these tests)."""
    def wait(self, timeout=None):
        return self.is_set()


class FakeProc:
    """A Windows process stand-in: one .text section, its reads counted; alive for `alive` polls."""
    TEXT = (".text", 0x1000, 0x400, 0x60000020)

    def __init__(self, alive=0):
        self.pid, self.text_reads, self.polls, self.closed = 7, 0, alive, False
        self.data = {}

    def module_base(self, name):
        return 0x140000000

    def read(self, addr, n):
        if addr == 0x140000000 + self.TEXT[1] and n == self.TEXT[2]:
            self.text_reads += 1
        return bytes(n)

    def write(self, addr, data):
        self.data[addr] = data

    def alive(self):
        self.polls -= 1
        return self.polls >= 0

    def close(self):
        self.closed = True


class Env:
    """os.environ with only the given BNGEARTH_* switches (restored after)."""
    NAMES = ("BNGEARTH_DTSMOOTH_OFF", "BNGEARTH_DTSMOOTH", "BNGEARTH_DTSMOOTH_WIN", "BNGEARTH_CLOUDCTL_OFF",
             "BNGEARTH_CLOUDCTL_WIN", "BNGEARTH_DTSMOOTH_CTL")

    def __init__(self, **kw):
        self.kw = kw

    def __enter__(self):
        self.old = {k: os.environ.pop(k, None) for k in self.NAMES}
        os.environ.update(self.kw)

    def __exit__(self, *exc):
        for k in self.NAMES:
            os.environ.pop(k, None)
            if self.old[k] is not None:
                os.environ[k] = self.old[k]


def status(user_dir, name):
    with open(os.path.join(user_dir, "temp", name)) as f:
        return f.read().split(": ", 1)[1].strip()


class Attach(unittest.TestCase):
    """enginepatch.attach on Windows: both patches off touch nothing; one .text read shared by both."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.user = temp.name
        os.makedirs(os.path.join(self.user, "temp"))
        self.procs = []
        from unittest import mock
        def make(pid):
            p = FakeProc()
            self.procs.append(p)
            return p
        for target, value in (("enginepatch.game_pid", lambda: 7), ("enginepatch.WinProcess", make),
                              ("enginepatch.keep_saying", lambda *a: None),
                              ("enginepatch.pe_sections", lambda read, base: [FakeProc.TEXT])):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def attach(self):
        return ep.attach(self.user, wait_s=5, log=lambda s: None, block=True, with_cloudctl=True, stop=NoWait())

    def test_both_off_touch_nothing(self):
        for env in ({"BNGEARTH_DTSMOOTH_OFF": "1", "BNGEARTH_CLOUDCTL_OFF": "1"},
                    {"BNGEARTH_DTSMOOTH_WIN": "0", "BNGEARTH_CLOUDCTL_WIN": "0"},
                    {"BNGEARTH_DTSMOOTH": "0", "BNGEARTH_CLOUDCTL_OFF": "1"}):
            with self.subTest(env=env), Env(**env):
                from unittest import mock
                with mock.patch("enginepatch.game_pid", side_effect=AssertionError("waited for the game")):
                    self.assertIsNone(self.attach())
                self.assertEqual(self.procs, [])        # no OpenProcess, no code read
                self.assertTrue(status(self.user, cc.STATUS_FILE).startswith("off (BNGEARTH_CLOUDCTL_"))
                self.assertTrue(status(self.user, ep.STATUS_FILE).startswith("off ("))

    def test_env_names(self):
        for env, want in (({}, None), ({"BNGEARTH_CLOUDCTL_OFF": "0"}, None),
                          ({"BNGEARTH_CLOUDCTL_OFF": "1"}, "BNGEARTH_CLOUDCTL_OFF=1"),
                          ({"BNGEARTH_CLOUDCTL_WIN": "0"}, "BNGEARTH_CLOUDCTL_WIN=0"),
                          ({"BNGEARTH_CLOUDCTL_WIN": "1"}, None)):
            with self.subTest(env=env), Env(**env):
                self.assertEqual(ep.cloudctl_env_off(), want)

    def test_one_text_read_for_both(self):
        with Env():
            self.attach()
        self.assertEqual(len(self.procs), 1)
        self.assertEqual(self.procs[0].text_reads, 1)
        self.assertTrue(self.procs[0].closed)
        self.assertIn("not applied", status(self.user, ep.STATUS_FILE))       # (the fake code has no hook)
        self.assertIn("another game build", status(self.user, cc.STATUS_FILE))

    def test_cloud_only_reads_once(self):
        with Env(BNGEARTH_DTSMOOTH_OFF="1"):
            self.attach()
        self.assertEqual(self.procs[0].text_reads, 1)


class DtSmoothStatus(unittest.TestCase):
    def test_dropped_seconds(self):
        """The stock line after a level: dropped is seconds (a double), said as such."""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "temp"))
            flag = os.path.join(d, "temp", ep.LEVEL_FLAG)
            proc = FakeProc(alive=10)
            dt = ep.DtSmoothWin(proc, d, lambda s: None)
            dt.block, dt.stop = 0x1000, NoWait()
            dt.stats = lambda: {"frames": 100, "capped": 3, "dropped": 0.25, "repaid": 0.125}
            calls = []

            def set_enabled(mode):
                calls.append(mode)
                if mode:
                    os.remove(flag)         # (the level ends at the next poll)
            dt.set_enabled = set_enabled
            open(flag, "w").close()
            dt.follow()
            self.assertEqual(calls[:2], [1, 0])
            self.assertIn("100 frames, 3 capped, 0.25 s dropped, 0.12 s repaid", status(d, ep.STATUS_FILE))


class SharedThread(unittest.TestCase):
    """dtsmooth and the cloud settings share one thread: a bug in either leaves the other running."""
    class Cloud:
        def __init__(self, fail=False):
            self.ticks, self.fail, self.said = [], fail, []

        def tick(self, on):
            self.ticks.append(on)
            if self.fail:
                raise ValueError("boom")

        def report(self, msg):
            self.said.append(msg)

    def test_dtsmooth_bug_keeps_clouds(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "temp"))
            ticks = []

            def tick(on):
                ticks.append(on)
                raise RuntimeError("dtsmooth bug")
            cloud = self.Cloud()
            ep.follow_level(FakeProc(alive=5), d, NoWait(), tick, cloud, lambda s: None)
            self.assertEqual(len(ticks), 1)
            self.assertEqual(len(cloud.ticks), 5)
            self.assertIn("stopped: internal error (RuntimeError: dtsmooth bug)", status(d, ep.STATUS_FILE))

    def test_cloud_bug_keeps_dtsmooth(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "temp"))
            ticks = []
            cloud = self.Cloud(fail=True)
            ep.follow_level(FakeProc(alive=5), d, NoWait(), ticks.append, cloud, lambda s: None)
            self.assertEqual(len(ticks), 5)
            self.assertEqual(len(cloud.ticks), 1)        # (dropped: not ticked again, not even the final restore)
            self.assertEqual(cloud.said, ["stopped: internal error (ValueError: boom)"])

    def test_both_broken_ends_the_thread(self):
        with tempfile.TemporaryDirectory() as d:
            proc = FakeProc(alive=100)
            ep.follow_level(proc, d, NoWait(), lambda on: 1 / 0, self.Cloud(fail=True), lambda s: None)
            self.assertEqual(proc.polls, 99)


class TransientAndOptional(unittest.TestCase):
    def test_transient_read_failure_is_waiting(self):
        """A failed ReadProcessMemory mid-session reads as Linux's ready/waiting, not a failed patch."""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "temp"))
            Path(d, "temp", cc.CTL_FILE).write_bytes(record(3))

            class Broken(Memory):
                def read(self, addr, n):
                    raise OSError("ReadProcessMemory(0x10, 8) failed: 299")
            cloud = cc.CloudCtlWin(Broken(), d, lambda m: None)
            cloud.layer, cloud.layer_id, cloud.vtable = 0x10, 0x18, 0x60
            cloud.tick(True)
            text = Path(d, "temp", cc.STATUS_FILE).read_text()
            self.assertIn("ready (waiting for a valid CloudLayer", text)
            import launcher
            self.assertEqual(launcher.patch_state(text)[0], "on")

    def test_not_switched_on_is_no_problem(self):
        import launcher
        off = {"cloudctl": lambda: False}
        on = {"cloudctl": lambda: True}
        msg = "not applied: another game build (regen: 0 matches); stock"
        kind, text = launcher.patch_row("cloudctl", "failed", msg, off)
        self.assertEqual(kind, "row")
        self.assertTrue(text.startswith("cloudctl: off (not switched on)"), text)
        self.assertEqual(launcher.patch_row("cloudctl", "on", "ready (x)", off), ("row", "cloudctl: off (not switched on)"))
        self.assertEqual(launcher.patch_row("cloudctl", "failed", msg, on), ("problem", msg))
        self.assertEqual(launcher.patch_row("dtsmooth", "failed", "x", off), ("problem", "x"))
        self.assertEqual(launcher.patch_row("dtsmooth", "on", "x", None), ("row", "dtsmooth: on"))

    def test_clouds_switched_on(self):
        import json
        import launcher
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(launcher.clouds_switched_on(d))
            self.assertFalse(launcher.clouds_switched_on(None))
            os.makedirs(os.path.join(d, "cdn"))
            path = os.path.join(d, "cdn", "cdn.json")
            for doc, want in (({"radar": {"clouds": True}}, True), ({"radar": {"clouds": "true"}}, False),
                              ({"radar": True}, False), ({}, False)):
                Path(path).write_text(json.dumps(doc))
                os.utime(path, (0, 0))          # (any age counts: the server's stale-if-error copy)
                self.assertEqual(launcher.clouds_switched_on(d), want, doc)
                self.assertEqual(launcher.optional_patches(d)["cloudctl"](), want)
            Path(path).write_text("{broken")
            self.assertFalse(launcher.clouds_switched_on(d))

    def test_launcher_waits_bounded(self):
        """The launcher's close waits for the patch thread's restore at most 5 s (join(5), not join())."""
        import ast
        tree = ast.parse((HERE.parents[1] / "launcher.py").read_text())
        joins = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "join" and isinstance(n.func.value, ast.Name) and n.func.value.id == "patch_thread"]
        self.assertEqual(len(joins), 1)
        self.assertEqual([ast.literal_eval(a) for a in joins[0].args], [5])


if __name__ == "__main__":
    unittest.main(verbosity=2)
