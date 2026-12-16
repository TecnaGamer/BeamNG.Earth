"""tq537: two in-process memos kept from whole reads (Rule K) gate on their own scope's inputs (Build.inputs_complete),
not on revisit.saveable, which also counts the process's faults (an uncovered thread's: revisit._orphans).

buildings.bridge_align's _ALIGN_MEMO (tq533) and tunnellids.Lids.cells (tq433) published only when saveable(rd). An
unrelated background failure in another thread (an _osm_warm shard fetch's FetchError, its source then in cooldown)
during a whole read kept the entry out; the next tile read the cell again and, its roads layer gone from MapData._mem
meanwhile, got the parquet stand-in: a different model position / no lid in that tile (tq533 check 2's witness: x1 118,
x2 100). This is the tq523 r1 fix (mapdata._lane_context, b34625100) for these two memos.

Fail before the fix (701a29e74): AlignProcessFault.test_process_fault_meanwhile_does_not_block_a_whole_alignment and
LidsProcessFault.test_process_fault_meanwhile_does_not_block_whole_lids. Pass before and after (guards): the
*_and_a_short_read_still_not_kept tests (a short read of the memo's own, a process fault meanwhile or not).
"""
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import buildings as bld  # noqa: E402
import revisit  # noqa: E402
import tunnellids  # noqa: E402
import test_tunnellids as tl  # noqa: E402  (the module, not its TestCases: unittest would run them here again)


def process_fault():
    """An unrelated fault in a thread no scope covers (as an _osm_warm FetchError): the process's (revisit._orphans)."""
    t = threading.Thread(target=revisit.fault, name="osmtags-warm")
    t.start()
    t.join()


class AlignProcessFault(unittest.TestCase):
    FP = {"bridge": True, "ax": 0, "u0": -100.0, "du": 2.0, "cols": [[-10.0, 10.0]] * 101}    # (u -100..100)
    KEY = (54, -31.9631, 115.8479)

    def setUp(self):
        import geodesy
        self.f = geodesy.EnuFrame(-31.9635, 115.8469)
        self.clean = np.c_[np.arange(-82.0, 119.0, 4.0) + 100.0, np.full(51, 50.0)]   # (the mapped bridge: 18 m on)
        bld._ALIGN_MEMO.clear()
        self.addCleanup(bld._ALIGN_MEMO.clear)

    def align(self, lines):
        with mock.patch.object(bld, "mapped_bridge_lines", side_effect=lines) as m:
            with revisit.scope() as b:
                xy = bld.bridge_align(self.f, self.FP, (100.0, 50.0), self.KEY, lambda k: object())
        return xy, b, m

    def test_process_fault_meanwhile_does_not_block_a_whole_alignment(self):
        o0 = revisit._orphans[0]

        def whole_with_a_fault_elsewhere(*_a):
            process_fault()
            return [self.clean]
        (x1, y1), b1, _m = self.align(whole_with_a_fault_elsewhere)
        self.assertGreater(revisit._orphans[0], o0, "the fixture: the other thread's fault is the process's")
        self.assertFalse(b1.complete, "tile 1's build is not kept (the process's fault), as before")
        self.assertAlmostEqual(x1, 118.0, delta=1.0)
        self.assertAlmostEqual(y1, 50.0, delta=0.5)
        self.assertEqual(len(bld._ALIGN_MEMO), 1, "the whole alignment kept despite the process's fault meanwhile")
        (x2, y2), b2, m2 = self.align(lambda *_a: [])     # (the re-read would be the stand-in: no bridge seen)
        self.assertEqual(m2.call_count, 0, "tile 2 served from the memo, not aligned again on the stand-in")
        self.assertEqual((x2, y2), (x1, y1))
        self.assertTrue(b2.complete)

    def test_process_fault_and_a_short_read_still_not_kept(self):
        """(guard) a short read of the alignment's own is not kept, a process fault meanwhile or not."""
        shorts = [("expires", lambda: revisit.expires(time.time() + 100.0)),
                  ("fault here", lambda: revisit.fault(here=True)),
                  ("fault lidar", lambda: revisit.fault(lidar=True)),
                  ("fault", revisit.fault)]
        for name, short in shorts:
            for outer in (True, False):
                with self.subTest(name, outer_scope=outer):
                    bld._ALIGN_MEMO.clear()

                    def lines(*_a):
                        process_fault()
                        short()
                        return [self.clean]
                    if outer:
                        _xy, b1, _m = self.align(lines)
                        self.assertFalse(b1.complete)
                    else:                   # (no build scope: the memo's own local scope alone)
                        with mock.patch.object(bld, "mapped_bridge_lines", side_effect=lines):
                            bld.bridge_align(self.f, self.FP, (100.0, 50.0), self.KEY, lambda k: object())
                    self.assertEqual(bld._ALIGN_MEMO, {}, "a short alignment is not kept")


class _Md:
    """mapdata stand-in: read(key) runs (the faults it says), then the roads: whole, or while short the stand-in without
    the tunnel with its fault said as mapdata._cell_collect says it (fault(here=True))."""
    def __init__(self, f, short_f, read=None):
        self.f, self.short_f, self.read, self.short, self.calls = f, short_f, read, False, []

    def cell(self, key, layers=None, kind=None):
        self.calls.append(str(key))
        if self.read is not None:
            self.read(key)
        if self.short:
            revisit.fault(here=True)
            return tl._Cell(self.short_f)
        return tl._Cell(self.f)


class LidsProcessFault(unittest.TestCase):
    ll = tl.LidsApplyTest.ll

    def setUp(self):
        tl.LidsApplyTest.setUp(self)
        self.f = self.features(self.lines, ["primary", "residential"], flags=[(0, "is_tunnel")])
        self.short_f = self.features(self.lines, ["primary", "residential"])
        self.at = self.ll([0.0], [0.0])

    def ask(self, lids):
        with revisit.scope() as b:
            z = lids.apply(*self.at, self.raw(*self.at))
        return float(z[0]), b

    def test_process_fault_meanwhile_does_not_block_whole_lids(self):
        md = _Md(self.f, self.short_f, read=lambda key: process_fault())
        lids = tunnellids.Lids(md, self.raw)
        o0 = revisit._orphans[0]
        z1, b1 = self.ask(lids)
        self.assertGreater(revisit._orphans[0], o0, "the fixture: the other thread's fault is the process's")
        self.assertFalse(b1.complete, "tile 1's build is not kept (the process's fault), as before")
        self.assertAlmostEqual(z1, 106.5, delta=0.05)
        n = len(md.calls)
        self.assertGreater(n, 0)
        self.assertEqual(len(lids.cells), n, "each whole cell's lids kept despite the process's fault meanwhile")
        md.read, md.short = None, True      # (a read now would be the stand-in: no tunnel, no lid)
        z2, b2 = self.ask(lids)
        self.assertEqual(len(md.calls), n, "tile 2 served from the memo, not built again on the stand-in")
        self.assertEqual(z2, z1)
        self.assertTrue(b2.complete)

    def test_process_fault_and_a_short_read_still_not_kept(self):
        """(guard) a short read of the lids' own is not kept, a process fault meanwhile or not."""
        shorts = [("expires", lambda: revisit.expires(time.time() + 100.0)),
                  ("fault here", lambda: revisit.fault(here=True)),
                  ("fault lidar", lambda: revisit.fault(lidar=True)),
                  ("fault", revisit.fault)]
        for name, short in shorts:
            for outer in (True, False):
                with self.subTest(name, outer_scope=outer):
                    def read(_key, short=short):
                        process_fault()
                        short()
                    lids = tunnellids.Lids(_Md(self.f, self.short_f, read=read), self.raw)
                    if outer:
                        _z, b = self.ask(lids)
                        self.assertFalse(b.complete)
                    else:                   # (no build scope: the lids' own local scope alone)
                        lids._cell(tl.mapcells_key())
                    self.assertEqual(len(lids.cells), 0, "short lids are not kept")


if __name__ == "__main__":
    unittest.main()
