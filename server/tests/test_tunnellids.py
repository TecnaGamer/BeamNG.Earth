"""Tunnel lids (tunnellids.py, GitHub #1083): a ground road over a tunnel that the bare-earth DEM puts at the tunnel's
floor gets its lid back."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roads  # noqa: E402
import tunnellids  # noqa: E402

TUNNEL = np.c_[np.linspace(-40.0, 40.0, 21), np.zeros(21)]     # 80 m along x, a primary's half width 5 m


def across(x, y0=-60.0, y1=60.0):
    return np.c_[np.full(61, x), np.linspace(y0, y1, 61)]


def trench(banks=(6.5, 6.5), half=8.0):
    """The DEM: the cutting's floor (0 m) |y| < half under the whole tunnel and its ramps, the banks beside it
    (south, north)."""
    def z_at(p):
        p = np.asarray(p, np.float64)
        y = p[:, 1]
        return np.where(np.abs(y) < half, 0.0, np.where(y < 0, banks[0], banks[1]))
    return z_at


def _crossings_ref(T, R):
    """tunnellids._crossings as it was written segment by segment (the reference its array form must equal bit for bit)."""
    import dnp
    sT = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(T, axis=0).T))]
    sR = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(R, axis=0).T))]
    out = []
    lo, hi = T.min(axis=0), T.max(axis=0)
    for j in range(len(R) - 1):
        p, q = R[j], R[j + 1]
        if (np.minimum(p, q) > hi).any() or (np.maximum(p, q) < lo).any():
            continue
        for i in range(len(T) - 1):
            got = tunnellids._cross(T[i], T[i + 1], p, q)
            if got is None:
                continue
            t, u = got
            a, b = T[i + 1] - T[i], q - p
            la, lb = dnp.hypot(*a), dnp.hypot(*b)
            if la <= 0 or lb <= 0:
                continue
            sin = abs(a[0] * b[1] - a[1] * b[0]) / (la * lb)
            c = (sT[i] + t * la, sR[j] + u * lb, float(sin))
            if not any(abs(c[0] - o[0]) < 0.5 and abs(c[1] - o[1]) < 0.5 for o in out):
                out.append(c)
    return out


class CrossingsTest(unittest.TestCase):
    def test_array_form_equals_the_segment_loop_to_the_bit(self):
        rng = np.random.default_rng(7)
        n_hits = 0
        for _ in range(60):
            T = np.cumsum(rng.normal(0, 12.0, (rng.integers(2, 80), 2)), axis=0)
            R = np.cumsum(rng.normal(0, 15.0, (rng.integers(2, 60), 2)), axis=0) + T[len(T) // 2] * rng.random()
            if rng.random() < 0.3:          # (shared vertices and repeated points: the 0.5 m dedupe and zero lengths)
                R[1:3] = T[1:3]
                R[4:5] = R[3:4]
            got, want = tunnellids._crossings(T, R), _crossings_ref(T, R)
            n_hits += len(want)
            self.assertEqual(got, want)
        self.assertGreater(n_hits, 50)


class LidsOfTest(unittest.TestCase):
    def test_a_square_over_a_cut_and_cover_gets_its_lid(self):
        # Suedtiroler Platz (#1): two ground roads 25 m apart over the Guertel, the DEM at the floor under both
        got = tunnellids.lids_of([(TUNNEL, 5.0)], [(across(-10.0), 3.0), (across(15.0), 3.0)], trench())
        x = np.array([-10.0, 15.0, 2.0, 2.0, -10.0, 30.0])
        y = np.array([0.0, 0.0, 0.0, 9.0, 40.0, 0.0])
        z = tunnellids.lid_z(got, x, y)
        np.testing.assert_allclose(z[:3], 6.5, atol=1e-6)      # under both roads and the square between them
        self.assertTrue(np.isfinite(z[3]), "the tunnel's width between them")
        self.assertTrue(np.isnan(z[4]), "not past the trench along the road")
        self.assertTrue(np.isnan(z[5]), "not past the roads along the tunnel: the rest stays open")

    def test_the_lid_under_a_bridge_mapped_as_ground_is_straight_between_its_abutments(self):
        # Kennedybruecke (#5): one bank 1 m, the other 4.2 m; the road on top climbs out at 5 m and 4.5 m either side
        def z_at(p):
            p = np.asarray(p, np.float64)
            y = p[:, 1]
            road = np.abs(p[:, 0]) < 4.0
            return np.where(np.abs(y) < 8.0, 0.0, np.where(road, np.where(y < 0, 5.0, 4.5),
                                                         np.where(y < 0, 1.0, 4.2)))
        got = tunnellids.lids_of([(TUNNEL, 5.0)], [(across(0.0), 4.0), (across(25.0), 3.0)], z_at)
        self.assertEqual(len(got), 1, "under the road that climbs out only: no lid at x 25, no fill between")
        xy, z, hw = got[0]
        self.assertAlmostEqual(hw, 4.0 + roads.TUNNEL_ROAD_CLEAR_M)
        self.assertAlmostEqual(float(z[0]), 5.0)
        self.assertAlmostEqual(float(z[-1]), 4.5)
        self.assertTrue((np.diff(z) <= 1e-9).all(), "straight from one abutment to the other")

    def test_a_wide_trench(self):
        # Capitol Crossing (#9): the road on top at the floor 50 m across, 6 m up beyond
        got = tunnellids.lids_of([(TUNNEL, 5.0)], [(across(0.0), 4.0)], trench(half=25.0))
        self.assertAlmostEqual(float(tunnellids.lid_z(got, np.array([0.0]), np.array([0.0]))[0]), 6.5)

    def test_what_stays_open(self):
        lid = tunnellids.lids_of
        self.assertEqual(lid([(TUNNEL, 5.0)], [(across(0.0), 4.0)], trench(banks=(0.5, 0.5))), [],
                         "a garage ramp: nothing rises on either side")
        self.assertEqual(lid([(TUNNEL, 5.0)], [(across(0.0), 4.0)], trench(banks=(6.0, 2.0))), [],
                         "the road on top is not out of the cut on one side")
        self.assertEqual(lid([(TUNNEL, 5.0)], [], trench()), [], "nothing over it (a footway is no road here)")

        def kept(p):        # Dupont Circle: the lid is in the DEM, the road on top at the banks' height
            p = np.asarray(p, np.float64)
            return np.where(np.abs(p[:, 0]) > 30.0, 0.0, 6.0)
        self.assertEqual(lid([(TUNNEL, 5.0)], [(across(0.0), 4.0)], kept), [])
        skew = np.c_[np.linspace(-60.0, 60.0, 61), np.linspace(-15.0, 15.0, 61)]
        self.assertEqual(lid([(TUNNEL, 5.0)], [(skew, 4.0)], trench()), [], "along the tunnel, not across it")

    def test_the_tunnel_finds_a_low_arch_under_the_lid(self):
        z_at = trench()
        got = tunnellids.lids_of([(TUNNEL, 5.0)], [(across(-10.0), 3.0), (across(15.0), 3.0)], z_at)
        s = np.hypot(*(TUNNEL - TUNNEL[0]).T)
        g = np.asarray(z_at(TUNNEL), np.float64)
        floor, kinds = roads.tunnel_sections(s, g)
        self.assertFalse(kinds.any(), "on the DEM alone: an open road")
        lz = tunnellids.lid_z(got, TUNNEL[:, 0], TUNNEL[:, 1])
        floor, kinds = roads.tunnel_sections(s, np.fmax(g, np.nan_to_num(lz, nan=-1e9)))
        self.assertTrue((kinds[(TUNNEL[:, 0] > -10) & (TUNNEL[:, 0] < 15)] == 1).all(), kinds)
        self.assertFalse(kinds[TUNNEL[:, 0] > 30].any(), "its ramps stay open")


class _Cell:
    def __init__(self, f):
        self.layers = {"roads": f}


class _Md:
    def __init__(self, f):
        self.f = f

    def cell(self, key, layers=None, kind=None):
        return _Cell(self.f)


class LidsApplyTest(unittest.TestCase):
    def setUp(self):
        from test_roads import features, LAT, LON, M_LAT, M_LON
        self.LAT, self.LON, self.M_LAT, self.M_LON = LAT, LON, M_LAT, M_LON

        def raw(la, lo):
            n = (np.asarray(la, np.float64) - LAT) * M_LAT
            return np.where(np.abs(n) < 8.0, 100.0, 106.5)
        self.raw = raw
        self.features = features
        self.lines = [[(-40, 0), (40, 0)], [(0, -60), (0, 60)]]

    def ll(self, e, n):
        return self.LAT + np.asarray(n, np.float64) / self.M_LAT, self.LON + np.asarray(e, np.float64) / self.M_LON

    def test_the_ground_gets_the_lid(self):
        f = self.features(self.lines, ["primary", "residential"], flags=[(0, "is_tunnel")])
        lids = tunnellids.Lids(_Md(f), self.raw)
        la, lo = self.ll([0.0, 0.0, 30.0, 0.0], [0.0, 30.0, 0.0, 5.0])
        z = lids.apply(la, lo, self.raw(la, lo))
        np.testing.assert_allclose(z, [106.5, 106.5, 100.0, 106.5], atol=0.05)
        la, lo = self.ll(0.0, 0.0)
        self.assertAlmostEqual(float(lids.apply(float(la), float(lo), 100.0)), 106.5, delta=0.05)
        grid = lids.apply(*self.ll(np.zeros((2, 3)), np.zeros((2, 3))), np.full((2, 3), 100.0))
        self.assertEqual(grid.shape, (2, 3))

    def test_a_footway_over_it_is_no_road(self):
        f = self.features(self.lines, ["primary", "footway"], flags=[(0, "is_tunnel")])
        la, lo = self.ll([0.0], [0.0])
        z = tunnellids.Lids(_Md(f), self.raw).apply(la, lo, self.raw(la, lo))
        self.assertAlmostEqual(float(z[0]), 100.0)


class _ShortMd:
    """mapdata stand-in: while short, each read says a revisit fault (as mapdata.cell for a stand-in layer) and hands
    the roads without the tunnel (what a short read leaves out); after, the whole roads. raise_: every read raises."""
    def __init__(self, short_f, f):
        self.short_f, self.f, self.short, self.raise_, self.calls = short_f, f, True, False, []

    def cell(self, key, layers=None, kind=None):
        import revisit
        self.calls.append(str(key))
        if self.raise_:
            raise OSError("map cell unreadable")
        if self.short:
            revisit.fault(here=True)
            return _Cell(self.short_f)
        return _Cell(self.f)


class FaultedBuildTest(unittest.TestCase):
    """tq433: a cell's lids built from a read that was short (a fault said in its scope) or failed are returned for
    that ask only: never kept for the process, the asker's own scope not complete; a clean build is kept, built once."""
    ll = LidsApplyTest.ll

    def setUp(self):
        LidsApplyTest.setUp(self)
        self.f = self.features(self.lines, ["primary", "residential"], flags=[(0, "is_tunnel")])
        self.at = self.ll([0.0], [0.0])

    def ask(self, lids):
        import revisit
        with revisit.scope() as b:
            z = lids.apply(*self.at, self.raw(*self.at))
        return float(z[0]), revisit.saveable(b)

    def test_a_short_map_read_is_not_kept(self):
        md = _ShortMd(self.features(self.lines, ["primary", "residential"]), self.f)
        lids = tunnellids.Lids(md, self.raw)
        z, clean = self.ask(lids)
        self.assertAlmostEqual(z, 100.0)                # (no tunnel read: no lid)
        self.assertFalse(clean, "the asker's scope has the short read")
        self.assertEqual(len(lids.cells), 0, "a short build is not kept")
        md.short = False
        z, clean = self.ask(lids)
        self.assertAlmostEqual(z, 106.5, delta=0.05)    # (built again from the whole read: the lid)
        self.assertTrue(clean)

    def test_a_short_elevation_read_is_not_kept(self):
        trench_raw, state = self.raw, {"short": True}

        def raw(la, lo):
            import revisit
            if state["short"]:
                revisit.fault(here=True)                # (a stand-in DEM tile, as dem._replay)
                return np.full(np.shape(la), 100.0)     # (flat: no trench, no lid)
            return trench_raw(la, lo)
        lids = tunnellids.Lids(_Md(self.f), raw)
        z, clean = self.ask(lids)
        self.assertAlmostEqual(z, 100.0)
        self.assertFalse(clean)
        self.assertEqual(len(lids.cells), 0)
        state["short"] = False
        z, clean = self.ask(lids)
        self.assertAlmostEqual(z, 106.5, delta=0.05)
        self.assertTrue(clean)

    def test_a_failed_read_is_a_fault(self):
        md = _ShortMd(self.f, self.f)
        md.raise_ = True
        lids = tunnellids.Lids(md, self.raw)
        z, clean = self.ask(lids)
        self.assertAlmostEqual(z, 100.0)
        self.assertFalse(clean, "no lids for want of the map: the asker is not kept")
        self.assertEqual(len(lids.cells), 0)

    def test_a_clean_build_is_kept_and_built_once(self):
        md = _ShortMd(self.f, self.f)
        md.short = False
        lids = tunnellids.Lids(md, self.raw)
        z, clean = self.ask(lids)
        self.assertAlmostEqual(z, 106.5, delta=0.05)
        self.assertTrue(clean)
        n = len(md.calls)
        self.assertEqual(len(lids.cells), n)
        self.assertEqual(sorted(md.calls), sorted(set(md.calls)), "each cell read once")
        z, clean = self.ask(lids)
        self.assertAlmostEqual(z, 106.5, delta=0.05)
        self.assertTrue(clean)
        self.assertEqual(len(md.calls), n, "served from the memo")


class _HookMd:
    """mapdata stand-in whose read runs read(key) (the fault it says), then hands the roads layer."""
    def __init__(self, f, read):
        self.f, self.read = f, read

    def cell(self, key, layers=None, kind=None):
        self.read(key)
        return _Cell(self.f)


class FaultReportTest(unittest.TestCase):
    """tq433 (Codex impl P2, P3): the lids' own scope must not hold back the faults of a caller no scope covers (the
    process's at once, as with no scope: another thread's build running meanwhile is not kept), and a fault said in a
    pool task the build hands work to is the build's (not kept) and its scoped asker's."""

    def setUp(self):
        FaultedBuildTest.setUp(self)
        self.lids_key = "k"

    ll = LidsApplyTest.ll

    def test_an_unscoped_callers_fault_is_the_processs_at_once(self):
        import threading
        import revisit
        faulted, go = threading.Event(), threading.Event()

        def read(key):
            revisit.fault()             # (an ordinary fault, the build goes on)
            faulted.set()
            self.assertTrue(go.wait(10))
        lids = tunnellids.Lids(_HookMd(self.f, read), self.raw)
        a = threading.Thread(target=lambda: lids._cell(mapcells_key()))
        with revisit.scope() as other:  # (thread B's build, running while A builds the cell)
            a.start()
            self.assertTrue(faulted.wait(10))
            saved = revisit.saveable(other)
            go.set()
        a.join(10)
        self.assertFalse(saved, "the fault reached the process at once")
        self.assertEqual(len(lids.cells), 0)

    def test_an_unscoped_callers_fault_is_the_processs_during_the_fault_call(self):
        """(Codex impl2 P2) BNGE_REVISIT_SITES on: thread A paused inside fault() at its first site lookup; thread B's
        open scope is already not saveable there (the base said the process's fault before any site lookup)."""
        import threading
        from unittest import mock
        import revisit
        at_site, go, paused = threading.Event(), threading.Event(), []

        def site():
            if threading.current_thread() is a and not paused:
                paused.append(1)
                at_site.set()
                self.assertTrue(go.wait(10))
            return "test.site"
        lids = tunnellids.Lids(_HookMd(self.f, lambda key: revisit.fault()), self.raw)
        a = threading.Thread(target=lambda: lids._cell(mapcells_key()))
        with mock.patch.object(revisit, "SITES", True), mock.patch.object(revisit, "_site", site):
            with revisit.scope() as other:
                a.start()
                self.assertTrue(at_site.wait(10))
                saved = revisit.saveable(other)
                go.set()
            a.join(10)
        self.assertFalse(saved, "the process's fault said before its site is looked up")
        self.assertEqual(len(lids.cells), 0)

    def test_an_unscoped_callers_here_fault_stays_its_own(self):
        import threading
        import revisit
        faulted, go = threading.Event(), threading.Event()

        def read(key):
            revisit.fault(here=True)    # (said where read: nothing else read it, as with no scope)
            faulted.set()
            self.assertTrue(go.wait(10))
        lids = tunnellids.Lids(_HookMd(self.f, read), self.raw)
        a = threading.Thread(target=lambda: lids._cell(mapcells_key()))
        with revisit.scope() as other:
            a.start()
            self.assertTrue(faulted.wait(10))
            go.set()
            a.join(10)
        self.assertTrue(revisit.saveable(other), "a here fault of an uncovered thread is no one else's")
        self.assertEqual(len(lids.cells), 0, "but the lids built on it are not kept")

    def _pool_read(self):
        from concurrent.futures import ThreadPoolExecutor
        import revisit
        pool = ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)

        def read(key):
            fn, own = revisit.task(lambda: revisit.fault(here=True))   # (a load in the pool, as dem / mapdata's)
            revisit.bind(pool.submit(fn), own).result()
        return read

    def test_a_pool_tasks_fault_is_the_builds_and_its_askers(self):
        import revisit
        lids = tunnellids.Lids(_HookMd(self.f, self._pool_read()), self.raw)
        with revisit.scope() as asker:
            lids._cell(mapcells_key())
        self.assertFalse(revisit.saveable(asker))
        self.assertEqual(len(lids.cells), 0)

    def test_a_pool_tasks_fault_unscoped_is_not_kept(self):
        lids = tunnellids.Lids(_HookMd(self.f, self._pool_read()), self.raw)
        lids._cell(mapcells_key())
        self.assertEqual(len(lids.cells), 0)


def mapcells_key():
    import mapcells
    return mapcells.CellKey(mapcells.ZOOM, 100, 100)


class OneBuildTest(unittest.TestCase):
    def test_two_askers_of_a_cell_build_it_once(self):
        import threading
        import time
        lids = tunnellids.Lids(None, None)
        calls = []

        def build(key):
            calls.append(key)
            time.sleep(0.2)
            return 1.0, 2.0, []
        lids._build = build
        out = []
        ts = [threading.Thread(target=lambda: out.append(lids._cell("k"))) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(calls, ["k"])
        self.assertEqual(out, [(1.0, 2.0, [])] * 4)


if __name__ == "__main__":
    unittest.main()
