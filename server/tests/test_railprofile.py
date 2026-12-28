"""railprofile.py: the beds of the rail lines as one surface, the same for every tile and grading cell (plan 035)."""
import os
import sys
import unittest
import unittest.mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import railprofile  # noqa: E402
import railways  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, features  # noqa: E402


def hill_xy(xy):
    la, lo, _ = FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
    return hill(la, lo)


def hill(la, lo):
    """A DEM: a gentle slope with a ridge (the line follows it)."""
    x, y, _ = FRAME.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
    return 10.0 + 0.01 * x + 3.0 * np.exp(-((x - 300.0) / 40.0) ** 2)


class RailProfileTest(unittest.TestCase):
    def setUp(self):
        railprofile._NODES.clear()
        # a long line, with a bridge 330 m east of the seam at x = 256: the deck's ramp climbs past a tile's reach
        self.f = features([[(-600.0, 100.0), (586.0, 100.0)], [(586.0, 100.0), (610.0, 100.0)],
                           [(610.0, 100.0), (1500.0, 100.0)]],
                          ["standard_gauge"] * 3, subtypes=["rail"] * 3, flags=[(1, "is_bridge")])
        self.load = lambda key: self.f
        self.keys = lambda frame, box, reach: [0]
        self._cells = railways.cells_near
        railways.cells_near = self.keys

    def tearDown(self):
        railways.cells_near = self._cells

    def beds(self, tx):
        rails = railways.parts(FRAME, [self.f], roads.tile_bbox(tx, 0), clip=True)
        got = railprofile.beds(FRAME, "t", self.load, hill_xy, rails)
        return {(fid, kind, round(float(x), 2), round(float(y), 2)): float(z)
                for (fid, _c, kind, xy), zs in zip(rails, got) for (x, y), z in zip(xy, zs)}

    def test_the_bed_is_the_same_whichever_tile_asks(self):
        a, b = self.beds(0), self.beds(1)
        common = set(a) & set(b)
        self.assertGreater(len(common), 100, "the tiles share their overlap's points")
        for k in common:
            self.assertAlmostEqual(a[k], b[k], places=6, msg=str(k))

    def test_no_point_is_left_without_a_bed(self):
        for tx in (0, 1, 2):
            self.assertTrue(np.isfinite(list(self.beds(tx).values())).all())

    def test_the_nodes_beds_are_blended_continuously(self):
        # points across a lattice line (x = 256) a few cm apart differ by the bed's grade only, not by a node's step
        bed = self.beds(0) | self.beds(1)
        pts = sorted((k[2], z) for k, z in bed.items() if k[1] == "ground")
        xs = np.array([p[0] for p in pts])
        zs = np.array([p[1] for p in pts])
        order = np.argsort(xs)
        step = np.abs(np.diff(zs[order]) / np.maximum(np.diff(xs[order]), 1e-9))
        self.assertLess(float(step.max()), 0.1, "no step along the line: grade stays small (0.1 = 10 %)")

    def test_smoothing_levels_a_bump_but_pins_the_ends_and_limits_the_cut(self):
        xy = np.c_[np.arange(0.0, 400.0, 2.0), np.zeros(200)]
        zb = 10.0 + np.where(np.abs(xy[:, 0] - 200.0) < 6.0, 2.0, 0.0)          # a 12 m, 2 m high spike
        z = railprofile.smooth(xy, zb)
        self.assertLess(float(z.max()), 10.0 + 0.5, "the spike is levelled to a bump under half a metre")
        self.assertEqual(float(z[0]), float(zb[0]))
        self.assertEqual(float(z[-1]), float(zb[-1]))
        self.assertLessEqual(float(np.abs(z - zb).max()), railprofile.MAX_CUT_M + 1e-9)
        ramp = 10.0 + 0.01 * xy[:, 0]
        np.testing.assert_allclose(railprofile.smooth(xy, ramp), ramp, atol=1e-6, err_msg="a straight grade stays")

    def test_a_tram_is_left_to_the_window_profile(self):
        got = railprofile.beds(FRAME, "t", self.load, hill_xy, [("t", "tram", "ground", np.array([[0.0, 0.0], [2.0, 0.0]]))])
        self.assertTrue(np.isnan(got[0]).all())


class JoinBedsTest(unittest.TestCase):
    def line(self, p0, p1, step=2.0):
        n = int(np.hypot(p1[0] - p0[0], p1[1] - p0[1]) // step) + 1
        t = np.linspace(0.0, 1.0, n)
        return np.c_[p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t]

    def test_a_crossover_is_brought_to_the_beds_of_both_lines_it_joins(self):
        a = self.line((0.0, 0.0), (600.0, 0.0))
        b = self.line((0.0, 4.5), (600.0, 4.5))
        c = self.line((100.0, 0.0), (148.0, 4.5))           # its ends on a and b, 48 m long
        za, zb_ = np.full(len(a), 100.0), np.full(len(b), 100.0)
        zc = np.linspace(100.45, 99.42, len(c))             # laid from its own ground: 0.45 over, 0.58 under
        rails = [("a", "standard_gauge", "ground", a), ("b", "standard_gauge", "ground", b),
                 ("c", "standard_gauge", "ground", c)]
        out = railprofile.join_beds(rails, [za, zb_, zc])
        self.assertAlmostEqual(float(out[2][0]), 100.0, places=6)
        self.assertAlmostEqual(float(out[2][-1]), 100.0, places=6)
        self.assertLess(float(np.abs(out[2] - 100.0).max()), 0.05, "level between the two")
        np.testing.assert_array_equal(out[0], za)
        with unittest.mock.patch.object(railprofile, "JOIN_ON", False):
            self.assertEqual(float(railprofile.join_beds(rails, [za, zb_, zc])[2][0]), float(zc[0]))

    def test_a_siding_leaving_a_line_runs_the_difference_out_and_a_joint_is_left(self):
        a = self.line((0.0, 0.0), (600.0, 0.0))
        s = self.line((100.0, 0.0), (400.0, 40.0))
        za, zs = np.full(len(a), 100.0), np.full(len(s), 100.5)
        rails = [("a", "standard_gauge", "ground", a), ("s", "standard_gauge", "ground", s)]
        out = railprofile.join_beds(rails, [za, zs])
        self.assertAlmostEqual(float(out[1][0]), 100.0, places=6)
        self.assertAlmostEqual(float(out[1][-1]), 100.5, places=6, msg="its free end is as laid")
        self.assertGreater(float(out[1][len(s) // 2]), 100.49, "and far on, as laid")
        ahead = self.line((600.0, 0.0), (900.0, 0.0))       # a joint: this line starts where a ends
        out = railprofile.join_beds([rails[0], ("j", "standard_gauge", "ground", ahead)],
                                    [za, np.full(len(ahead), 103.0)])
        self.assertEqual(float(out[1][0]), 103.0)


class _CountingEf:
    """earthfast with its rail_join_beds calls counted (everything else passed through)."""
    def __init__(self, ef):
        self._ef, self.joins = ef, 0

    def rail_join_beds(self, *a):
        self.joins += 1
        return self._ef.rail_join_beds(*a)

    def __getattr__(self, name):
        return getattr(self._ef, name)


class JoinMemoTest(unittest.TestCase):
    """_join_flat's memo of earthfast.rail_join_beds (tq267): an answer served from it is the kernel's bytes for the
    same arguments, every argument is in its key (a changed byte is asked of the kernel again), a served answer is a
    copy, and off / shed / over budget it computes as before."""

    def setUp(self):
        railprofile.clear_memory()
        self.ef = _CountingEf(railprofile.fast._ef)
        p = unittest.mock.patch.object(railprofile.fast, "_ef", self.ef)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(railprofile.clear_memory)

    @staticmethod
    def case(seed):
        """Random rail sets round a yard: parts of a few features (some sharing a feature id), tram and bridge parts,
        ends on other parts' lines, heights with NaN / -0.0 / huge values, a window or none."""
        rng = np.random.default_rng(seed)
        rails = []
        for k in range(int(rng.integers(1, 9))):
            n = int(rng.integers(1, 40))
            p0 = rng.uniform(-200.0, 200.0, 2)
            if k and rng.random() < 0.5:            # (an end on an earlier part's line: a switch)
                q = rails[int(rng.integers(0, k))][3]
                p0 = q[int(rng.integers(0, len(q)))] + rng.uniform(-1.5, 1.5, 2)
            d = rng.normal(0.0, 1.0, 2)
            d *= 2.0 / max(float(np.hypot(*d)), 1e-9)
            xy = p0 + np.arange(n)[:, None] * d + rng.normal(0.0, 0.05, (n, 2))
            fid = f"f{int(rng.integers(0, 4))}"
            cls = "tram" if rng.random() < 0.15 else "standard_gauge"
            kind = "bridge" if rng.random() < 0.15 else "ground"
            rails.append((fid, cls, kind, xy))
        xy, off = railprofile._flat(rails)
        z = rng.uniform(90.0, 110.0, len(xy))
        for v in (np.nan, -0.0, 1e300):
            if len(z) and rng.random() < 0.3:
                z[int(rng.integers(0, len(z)))] = v
        inside = None if rng.random() < 0.4 else \
            tuple(float(v) for v in (*rng.uniform(-150, 0, 2), *rng.uniform(0, 150, 2)))
        return rails, xy, off, z, inside

    @staticmethod
    def kernel(rails, xy, off, z, inside):
        """The kernel asked directly, as _join_flat asked it before the memo."""
        ids = {}
        group = np.array([ids.setdefault(r[0], len(ids)) for r in rails], np.int64)
        elig = np.array([k == "ground" and c != "tram" for _f, c, k, _xy in rails], bool)
        box = tuple(float(v) for v in inside) if inside is not None else (float("nan"),) * 4
        return railprofile.fast._ef._ef.rail_join_beds(xy, off, np.ascontiguousarray(z, np.float64), group, elig, box,
                                                       railprofile.JOIN_M, railprofile.JOIN_INTERIOR_M,
                                                       railprofile.JOIN_REACH_M)

    def same(self, a, b, msg=None):
        self.assertIs(type(a), type(b), msg)
        self.assertEqual((a.dtype, a.shape), (b.dtype, b.shape), msg)
        self.assertEqual(a.tobytes(), b.tobytes(), msg)

    def test_a_served_answer_is_the_kernels_bytes(self):
        for seed in range(60):
            rails, xy, off, z, inside = self.case(seed)
            want = self.kernel(rails, xy, off, z, inside)
            n0 = self.ef.joins
            first = railprofile._join_flat(rails, xy, off, z, inside)
            again = railprofile._join_flat(rails, xy.copy(), off.copy(), z.copy(), inside)
            self.same(first, want, seed)
            self.same(again, want, seed)
            self.assertEqual(self.ef.joins - n0, 1, f"{seed}: the second ask served from the memo")
            self.assertTrue(again.flags.writeable and again.flags.c_contiguous)
            again[...] = 7.0                        # (a served answer is the caller's own)
            self.same(railprofile._join_flat(rails, xy, off, z, inside), want, seed)

    def test_join_beds_replays_byte_identical(self):
        for seed in range(30):
            rails, xy, off, z, inside = self.case(100 + seed)
            zs = np.split(z, off[1:-1])
            with unittest.mock.patch.object(railprofile, "JOIN_MEMO_ON", False):
                want = railprofile.join_beds(rails, zs, inside)
            n0 = self.ef.joins
            got1 = railprofile.join_beds(rails, zs, inside)
            got2 = railprofile.join_beds(rails, zs, inside)
            self.assertEqual(self.ef.joins - n0, 1, seed)
            for w, a, b in zip(want, got1, got2):
                self.same(a, w, seed)
                self.same(b, w, seed)

    def test_every_argument_is_in_the_key(self):
        line = JoinBedsTest.line
        a = line(None, (0.0, 0.0), (600.0, 0.0))
        b = line(None, (0.0, 4.5), (600.0, 4.5))
        c = line(None, (100.0, 0.0), (148.0, 4.5))
        rails = [("a", "standard_gauge", "ground", a), ("b", "standard_gauge", "ground", b),
                 ("c", "standard_gauge", "ground", c)]
        xy, off = railprofile._flat(rails)
        z = np.r_[np.full(len(a), 100.0), np.full(len(b), 100.0), np.linspace(100.45, 99.42, len(c))]
        z[3] = 0.0
        inside = None
        railprofile._join_flat(rails, xy, off, z, inside)
        z1 = z.copy()
        z1[len(a) + len(b) + 1] = np.nextafter(z1[len(a) + len(b) + 1], np.inf)     # (one ulp)
        zneg = z.copy()
        zneg[3] = -0.0
        xy1 = xy.copy()
        xy1[0, 1] = np.nextafter(xy1[0, 1], -np.inf)
        regroup = rails[:2] + [("a",) + rails[2][1:]]   # (c one feature with a: group 0, 1, 0)
        tram = [(f, "tram", kd, p) for f, _c, kd, p in rails[:1]] + rails[1:]
        variants = [
            ("z", (rails, xy, off, z1, inside)),
            ("-0.0", (rails, xy, off, zneg, inside)),
            ("xy", (rails, xy1, off, z, inside)),
            ("group", (regroup, xy, off, z, inside)),
            ("elig", (tram, xy, off, z, inside)),
            ("box", (rails, xy, off, z, (-1.0, -1.0, 1.0, 1.0) if inside is None else None)),
        ]
        off1 = off.copy()
        off1[1] -= 1                                # (the same points split differently)
        variants.append(("off", (rails, xy, off1, z, inside)))
        for name, args in variants:
            n0 = self.ef.joins
            got = railprofile._join_flat(*args)
            self.assertEqual(self.ef.joins - n0, 1, f"{name}: a different argument is asked of the kernel")
            self.same(got, self.kernel(*args), name)
        for const, v in (("JOIN_M", 2.5), ("JOIN_INTERIOR_M", 3.5), ("JOIN_REACH_M", 61.0)):
            with unittest.mock.patch.object(railprofile, const, v):
                n0 = self.ef.joins
                got = railprofile._join_flat(rails, xy, off, z, inside)
                self.assertEqual(self.ef.joins - n0, 1, const)
                self.same(got, self.kernel(rails, xy, off, z, inside), const)

    def test_off_shed_and_budget(self):
        rails, xy, off, z, inside = self.case(3)
        with unittest.mock.patch.object(railprofile, "JOIN_MEMO_ON", False):
            n0 = self.ef.joins
            railprofile._join_flat(rails, xy, off, z, inside)
            railprofile._join_flat(rails, xy, off, z, inside)
            self.assertEqual(self.ef.joins - n0, 2, "off: every join computed")
            self.assertEqual(len(railprofile._JOINS), 0)
        railprofile._join_flat(rails, xy, off, z, inside)
        self.assertEqual(len(railprofile._JOINS), 1)
        railprofile.clear_memory()
        self.assertEqual((len(railprofile._JOINS), railprofile._JOINS_BYTES[0]), (0, 0))
        with unittest.mock.patch.object(railprofile, "JOIN_MEMO_BYTES", 8 * len(z) + 8):
            for seed in (3, 4, 5, 6):
                railprofile._join_flat(*self.case(seed))
            self.assertLessEqual(railprofile._JOINS_BYTES[0], railprofile.JOIN_MEMO_BYTES)
            self.assertEqual(railprofile._JOINS_BYTES[0], sum(a.nbytes for a in railprofile._JOINS.values()))
            for a in railprofile._JOINS.values():
                self.assertFalse(a.flags.writeable)


class NodeMemoFaultTest(RailProfileTest):
    """A node made on a short read of the ground is not kept (TecnaGamer's review of #1248): the build that read short is
    built again on the full DEM, and that rebuild must make the node again, reading (and faulting) anew."""

    def test_a_node_made_on_a_short_read_is_made_again(self):
        import revisit
        short = [True]

        def ground(xy):
            if short[0]:
                revisit.fault()             # (as dem.py where a lidar sheet is not there yet)
                return hill_xy(xy) - 5.0
            return hill_xy(xy)
        rails = railways.parts(FRAME, [self.f], roads.tile_bbox(0, 0), clip=True)
        with revisit.scope() as b:
            first = railprofile.beds(FRAME, "f", self.load, ground, rails)
        self.assertFalse(b.complete, "the build itself saw the fault")
        self.assertEqual(len(railprofile._NODES), 0, "no node kept")
        short[0] = False
        with revisit.scope() as b:
            again = railprofile.beds(FRAME, "f", self.load, ground, rails)
        self.assertTrue(b.complete)
        self.assertGreater(len(railprofile._NODES), 0, "made on the full ground: kept")
        gap = max(float(np.nanmax(z1 - z0)) for z0, z1 in zip(first, again))
        self.assertAlmostEqual(gap, 5.0, places=3, msg="the rebuild has the full ground's beds")

    def test_a_short_node_is_made_once_a_call(self):
        """Every line through a node asks for it: read short, it was made again for each of them (4 or more a line)."""
        import revisit

        def ground(xy):
            revisit.fault()
            return hill_xy(xy)
        rails = railways.parts(FRAME, [self.f], roads.tile_bbox(0, 0), clip=True)
        rails = [(f"{fid}/{n}", cls, kind, xy) for n in range(3) for fid, cls, kind, xy in rails] + rails
        made, make = [], railprofile._make_node

        def counted(frame, load, g, ix, iy):
            made.append((ix, iy))
            return make(frame, load, g, ix, iy)
        with unittest.mock.patch.object(railprofile, "_make_node", counted):
            got = railprofile.beds(FRAME, "f", self.load, ground, rails)
            self.assertEqual(len(made), len(set(made)))
            n = len(made)
            with revisit.scope() as b:
                again = railprofile.beds(FRAME, "f", self.load, ground, rails)
        self.assertEqual(len(made), 2 * n, "the next call makes them again")
        self.assertFalse(b.complete)
        alone = [railprofile.beds(FRAME, "f", self.load, ground, [r])[0] for r in rails]
        for a, b_, c in zip(got, again, alone):
            np.testing.assert_array_equal(a, b_)
            np.testing.assert_array_equal(a, c)

    def test_a_pool_tasks_fault_counts_too(self):
        import revisit
        from runtimeprofiler import ThreadPoolExecutor
        pool = ThreadPoolExecutor(1)

        def far(xy):
            revisit.fault()
            return hill_xy(xy)

        def ground(xy):                     # (dem.py reads its tiles in its fetch pool)
            return pool.submit(far, xy).result()
        rails = railways.parts(FRAME, [self.f], roads.tile_bbox(0, 0), clip=True)
        railprofile.beds(FRAME, "p", self.load, ground, rails)
        pool.shutdown()
        self.assertEqual(len(railprofile._NODES), 0)

    def test_a_nodes_beds_by_line_and_centimetre(self):
        """earthfast.rail_node_pack / RailNode.find: a point two parts of a line share has the later part's height, a
        key a centimetre off is found, another kind or line is not, a miss is NaN."""
        rails = [("a", "rail", "ground", np.array([[0.0, 0.0], [1.0, 0.0], [2.0, 0.0]])),
                 ("a", "rail", "bridge", np.array([[2.0, 0.0], [3.0, 0.0]])),
                 ("a", "rail", "ground", np.array([[2.0, 0.0], [2.5, 0.0]])),
                 ("b", "rail", "ground", np.array([[1.0, 0.0]]))]
        xy, off = railprofile._flat(rails)
        z = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0])
        groups = {}
        group = np.array([groups.setdefault((f, k), len(groups)) for f, _c, k, _xy in rails], np.int64)
        node = (groups, railprofile.fast._ef.rail_node_pack(railprofile._cm(xy), z, off, group, len(groups)))
        self.assertEqual(railprofile._points(node), 7)
        q = railprofile._cm(np.array([[2.0, 0.0], [1.0, 0.01], [9.0, 9.0], [0.0, 0.0]]))
        np.testing.assert_array_equal(railprofile._find(node, "a", "ground", q), [6.0, 2.0, np.nan, 1.0])
        np.testing.assert_array_equal(railprofile._find(node, "a", "bridge", q), [4.0, np.nan, np.nan, np.nan])
        np.testing.assert_array_equal(railprofile._find(node, "b", "ground", q), [np.nan, 8.0, np.nan, np.nan])
        self.assertTrue(np.isnan(railprofile._find(node, "c", "ground", q)).all())
        self.assertTrue(np.isnan(railprofile._find(railprofile._EMPTY, "a", "ground", q)).all())


def valley(xy):
    """Flat ground at 10 m with a river valley 40 m deep at x = 3000, mid-tunnel: the tunnel dives for it from 2 km off,
    farther than any node's window reaches."""
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    return 10.0 - 40.0 * np.exp(-((xy[:, 0] - 3000.0) / 60.0) ** 2)


class RailTunnelWindowsTest(unittest.TestCase):
    """A rail tunnel is laid once, whole, for every window (railprofile.tunnel_beds; Codex's review of 61fc2e899: each
    lattice node laid its own window's view of a 3 km tunnel, the portal 700 m off seen by one node and not the next:
    -8.3 m and -59.4 m at one point, a 20 % grade in the blend on a 2 % line)."""

    def setUp(self):
        railprofile._NODES.clear()
        railprofile._TUNNELS.clear()
        self.f = features([[(-300.0, 100.0), (6600.0, 100.0)]], ["standard_gauge"], subtypes=["rail"],
                          flags=[(0, "is_tunnel", 300.0 / 6900.0, 6300.0 / 6900.0)])
        self._cells = railways.cells_near
        railways.cells_near = lambda frame, box, reach=0.0: [0]
        self._on = railways.TUNNELS_ON
        railways.TUNNELS_ON = True

    def tearDown(self):
        railways.cells_near = self._cells
        railways.TUNNELS_ON = self._on

    def beds(self, tx):
        rails = railways.parts(FRAME, [self.f], roads.tile_bbox(tx, 0), clip=True)
        got = railprofile.beds(FRAME, "t", lambda key: self.f, valley, rails)
        return {(round(float(x), 2), round(float(y), 2)): float(z)
                for (fid, _c, kind, xy), zs in zip(rails, got) if kind == "tunnel" for (x, y), z in zip(xy, zs)}

    def test_every_window_lays_the_tunnel_alike(self):
        tiles = [self.beds(tx) for tx in range(0, 24)]     # (the tunnel's windows)
        for a, b in zip(tiles, tiles[1:]):
            common = set(a) & set(b)
            self.assertGreater(len(common), 100)
            for k in common:
                self.assertEqual(a[k], b[k], msg=str(k))
        whole = {}
        for t in tiles:
            whole.update(t)
        pts = sorted(whole)
        x = np.array([p[0] for p in pts])
        z = np.array([whole[p] for p in pts])
        dx, dz = np.diff(x), np.diff(z)
        ok = dx > 0.5
        # (the keys' x to the centimetre: 1 % of a 2 m step)
        self.assertLessEqual(float(np.abs(dz[ok] / dx[ok]).max()), railways.GRADE * 1.01, "the line's grade, every window")
        g = valley(np.c_[x, np.full(len(x), 100.0)])
        top = z + railways.TUNNEL_NEED_M - railways.TUNNEL_COVER_M
        inner = (x > 500) & (x < x[-1] - 500)
        self.assertTrue((top[inner] <= g[inner] - railways.TUNNEL_COVER_M + 1e-6).all(),
                        "its cover under the ground, the river's valley too")
        self.assertAlmostEqual(float(z[0]), 10.0, delta=0.05, msg="at the west portal's bed")
        self.assertAlmostEqual(float(z[-1]), 10.0, delta=0.05, msg="at the east portal's bed")

    # (Codex r263b 1, tq264: the chain's portals were found outside the scope that kept the tunnel, under a key without
    # them; a portal missed on a short read gave a bed without it, kept and handed to the complete builds after)
    def short_map(self, fault):
        """The tunnel's feature without its ground parts (their cells not read yet): the same chain, no portal."""
        import revisit
        short = features([[(0.0, 100.0), (6000.0, 100.0)]], ["standard_gauge"], subtypes=["rail"],
                         flags=[(0, "is_tunnel", 0.0, 1.0)])

        def load(key):
            if fault:
                revisit.fault()
            return short
        return load

    def tunnel(self, load):
        import revisit
        rails = [r for r in railways.parts(FRAME, [self.f], (2000.0, 50.0, 2100.0, 150.0), clip=True)
                 if r[2] == "tunnel"]
        with revisit.scope() as b:
            z = railprofile.tunnel_beds(FRAME, "t", load, valley, rails)[0]
        return z, b.complete

    def fresh(self):
        railprofile._TUNNELS.clear()
        railprofile._NODES.clear()
        return self.tunnel(lambda key: self.f)

    def test_a_tunnel_laid_on_a_short_map_read_is_not_kept(self):
        want, ok = self.fresh()
        self.assertTrue(ok)
        railprofile._TUNNELS.clear()
        railprofile._NODES.clear()
        z, ok = self.tunnel(self.short_map(fault=True))
        self.assertFalse(ok)
        self.assertGreater(float(np.abs(z - want).max()), 1.0, "(the fixture: a portal-less bed differs)")
        self.assertEqual(len(railprofile._TUNNELS), 0, "a bed laid on a short read is not kept")
        got, ok = self.tunnel(lambda key: self.f)
        self.assertTrue(ok)
        np.testing.assert_array_equal(got, want, "the complete build after it lays the whole tunnel")

    def test_other_portals_on_the_same_ends_are_one_entry(self):
        """A chain read with other portals and no fault (the same ends and count) is the same entry: the key is the
        ends and count alone (Codex r265b P1: portals in the key split one tunnel's entry between two map copies)."""
        want, _ok = self.fresh()
        railprofile._TUNNELS.clear()
        railprofile._NODES.clear()
        self.tunnel(self.short_map(fault=False))
        self.assertEqual(len(railprofile._TUNNELS), 1)
        got, ok = self.tunnel(lambda key: self.f)
        self.assertTrue(ok)
        self.assertEqual(len(railprofile._TUNNELS), 1, "one entry per chain ends and count")


class RailTunnelCopiesTest(unittest.TestCase):
    """A tunnel split by the map into parts, one part crossing a map cell's edge with its two cells' copies 2 mm apart:
    the walk from a part in the west cell reads the west copy, the walk from that part in the east cell the east one,
    and the 2 mm put its end on either side of the 0.5 m join to the east portal (TUNNEL_JOIN_M). Every window must take
    its points from one entry and one bed (Codex r265b P1: the portals in the key split them, 8.3 m apart). The real map
    cell selector (railways.cells_near) picks the cells."""

    def setUp(self):
        import mapcells
        from test_roads import LAT, LON, M_LON
        railprofile._NODES.clear()
        railprofile._TUNNELS.clear()
        self._on = railways.TUNNELS_ON
        railways.TUNNELS_ON = True
        self.addCleanup(setattr, railways, "TUNNELS_ON", self._on)
        self.west = mapcells.cell_of(LAT, LON)
        self.east = mapcells.CellKey(self.west.z, self.west.x + 1, self.west.y)
        n = 1 << self.west.z
        self.edge = round((((self.west.x + 1) / n * 360.0 - 180.0) - LON) * M_LON)    # m east of the origin
        x = np.array([self.edge + 1400.0, self.edge + 1401.0])
        la, lo = np.full(2, LAT), LON + x / M_LON
        ex, ey, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
        self.k = float(np.hypot(ex[1] - ex[0], ey[1] - ey[0]))     # (frame m per fixture m there)

    def fixture(self, nparts, dx, gap):
        """(load, x of each tunnel part's middle, the cell of each window): nparts tunnel parts west to east, the last
        crossing the edge; its east copy dx (frame m) longer, the east portal gap (frame m) past that copy's end."""
        dx, gap, y = dx / self.k, gap / self.k, 100.0
        # (all of it but the last part's east end in the west cell, ~1.9 km wide here; the portal in the east one)
        xs = [self.edge - 400.0 - 300.0 * (nparts - 1) + 300.0 * i for i in range(nparts)] + [self.edge + 1400.0012]
        west0 = xs[0] - 300.0
        lines = [[(west0 - 300.0, y), (west0, y)], [(west0, y), (xs[0], y)]]
        lines += [[(xs[i], y), (xs[i + 1], y)] for i in range(nparts)]
        # (the first tunnel part runs from west0 to xs[0]: nparts + 1 tunnel parts in all, the last over the edge)
        ids = ["g1"] + [f"t{i}" for i in range(nparts + 1)]
        w = features(lines, ["standard_gauge"] * len(lines), subtypes=["rail"] * len(lines), ids=ids,
                     flags=[(i, "is_tunnel") for i in range(1, len(lines))])
        end = xs[-1] + dx
        e = features([[(xs[-2], y), (end, y)], [(end + gap, y), (end + 300.0, y)]], ["standard_gauge"] * 2,
                     subtypes=["rail"] * 2, ids=[ids[-1], "g2"], flags=[(0, "is_tunnel")])
        empty = features([], [], subtypes=[])

        def load(key):
            return w if key == self.west else e if key == self.east else empty
        mids = [(west0 + xs[0]) / 2] + [(xs[i] + xs[i + 1]) / 2 for i in range(nparts - 1)] + [xs[-1] - 300.0]
        cells = [self.west] * nparts + [self.east]
        return load, mids, cells

    def bed(self, load, x, cell):
        import revisit
        rails = [r for r in railways.parts(FRAME, [load(cell)], (x - 50.0, 50.0, x + 50.0, 150.0), reach=1.0,
                                           clip=True) if r[2] == "tunnel"]
        self.assertEqual(len(rails), 1, "(the fixture: one tunnel part in the window)")
        with revisit.scope() as b:
            z = railprofile.tunnel_beds(FRAME, "t", load, valley, rails)[0]
        self.assertTrue(b.complete, "(the fixture: complete cells)")
        return rails[0], z

    def portals(self, load, x, cell):
        """(the fixture) the east portal the walk from the window's part at x finds, or None."""
        r = [q for q in railways.parts(FRAME, [load(cell)], (x - 50.0, 50.0, x + 50.0, 150.0), reach=1.0, clip=True)
             if q[2] == "tunnel"][0]
        start = [q for q in railprofile._parts_at(FRAME, load, r[3][len(r[3]) // 2]) if q[0] == r[0]][0]
        _parts, end = railprofile._walk(FRAME, load, start, True)
        return None if end is None else end[0][0]

    def check(self, nparts, dx, gap):
        load, mids, cells = self.fixture(nparts, dx, gap)
        self.assertNotEqual(self.portals(load, mids[0], cells[0]), self.portals(load, mids[-1], cells[-1]),
                            "(the fixture: the two copies fall either side of the join)")
        for order in (range(len(mids)), reversed(range(len(mids)))):
            railprofile._TUNNELS.clear()
            railprofile._NODES.clear()
            first = None
            for i in order:
                r, z = self.bed(load, mids[i], cells[i])
                if first is None:
                    first = railprofile._TUNNELS[next(iter(railprofile._TUNNELS))][1]
                self.assertEqual(len(railprofile._TUNNELS), 1, f"one entry, whichever part asks (part {i})")
            np.testing.assert_array_equal(railprofile._TUNNELS[next(iter(railprofile._TUNNELS))][1], first)

    def test_two_parts_one_entry_and_one_bed_either_order(self):
        self.check(1, 0.002, 0.499)

    def test_n_parts_one_entry_and_one_bed_either_order(self):
        self.check(3, 0.002, 0.499)

    def test_sub_millimetre_offsets(self):
        """Random copies' offsets (0.4-3 mm) and joins between them (ends kept to their centimetre)."""
        rng = np.random.default_rng(265)
        for _ in range(6):
            dx = float(rng.uniform(0.0004, 0.003))
            self.check(int(rng.integers(1, 4)), dx, 0.5 - float(rng.uniform(0.1, 0.9)) * dx)

    def test_a_bed_kept_meanwhile_by_another_thread_is_the_one(self):
        """Two threads lay one key at once (walks from two parts, two copies): each takes the first bed kept."""
        load, mids, cells = self.fixture(1, 0.002, 0.499)
        _r, alone = self.bed(load, mids[1], cells[1])
        railprofile._TUNNELS.clear()
        railprofile._NODES.clear()
        real = railprofile._tunnel_in
        other = {}

        def racing(*a):
            got = real(*a)
            if got is not None and got[2] and not other:   # (another thread keeps its bed under the key meanwhile)
                other["bed"] = (got[1][0], got[1][1] + 1.0)
                with railprofile._TUNNELS_LOCK:
                    railprofile._TUNNELS[got[0]] = other["bed"]
            return got
        with unittest.mock.patch.object(railprofile, "_tunnel_in", racing):
            _r, z = self.bed(load, mids[1], cells[1])
        self.assertEqual(len(railprofile._TUNNELS), 1)
        np.testing.assert_array_equal(z, alone + 1.0, "the bed the other thread kept, not its own")
        self.assertIs(railprofile._TUNNELS[next(iter(railprofile._TUNNELS))], other["bed"])

    @unittest.expectedFailure
    def test_the_bed_is_the_same_whichever_part_is_laid_first(self):
        """The whole invariant (one canonical copy per part): not met, as before 5b9f57727. The bed kept is the one
        laid first, with or without the east portal (tq265-roadnext-r2-design.md, the residual)."""
        load, mids, cells = self.fixture(1, 0.002, 0.499)
        got = []
        for i in (0, 1):
            railprofile._TUNNELS.clear()
            railprofile._NODES.clear()
            self.bed(load, mids[i], cells[i])
            got.append(railprofile._TUNNELS[next(iter(railprofile._TUNNELS))][1])
        np.testing.assert_array_equal(got[0], got[1])


class SharedNodesTest(unittest.TestCase):
    """roadshape._profile_rail_heads and the rail mesh share the ("beds", lat0, lon0) nodes: both read the ground at the
    centimetre centres, so a node is the same whichever made it first (tq264, Codex r263b 4: roadshape read exact
    points, and the mesh's beds depended on which of the two built a node first)."""

    def run_order(self, mesh_first):
        """(the mesh's beds [(z, ground)] from railways._beds, roadshape's rail heads {j: z}) made in one order, the
        nodes and the point memo cleared once before (warm within the run, as in a process)."""
        from types import SimpleNamespace
        import roadshape
        f = features([[(-600.0, 100.0), (1500.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])

        def elev(la, lo):       # (a steep hillside: the two sampling rules differ in their last bits)
            return hill(la, lo) + 0.37 * np.asarray(FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)[1])
        rails = railways.parts(FRAME, [f], roads.tile_bbox(0, 0), clip=True)
        store = SimpleNamespace(profile_bed_elev=elev, frame=FRAME, cell_fn=lambda k: f)
        # (the line as the map has it, so its samples are the nodes' points; a road crossing it at its 400th point)
        lines = [np.asarray(railways.parts(FRAME, [f], roads.tile_bbox(0, 0), clip=False)[0][3], np.float64)]
        crossings = [(0, 0, tuple(lines[0][400].tolist()))]
        railprofile._NODES.clear()
        railways._GROUND_MEMO.clear()

        def mesh():
            return railways._beds(FRAME, rails, railways.point_ground(FRAME, elev), [], load=lambda k: f, elev=elev)

        def heads():
            return roadshape._profile_rail_heads(store, lines, crossings, [0], ["id000"])
        with unittest.mock.patch.object(railprofile, "ENABLED", True):
            if mesh_first:
                m = mesh()
                h = heads()
            else:
                h = heads()
                self.assertGreater(len(railprofile._NODES), 0, "(the fixture: roadshape made the nodes)")
                m = mesh()
        self.assertTrue(h, "(the fixture: rail heads)")
        return m, h

    def test_the_mesh_beds_and_rail_heads_are_the_same_in_either_order(self):
        cells = railways.cells_near
        railways.cells_near = lambda frame, box, reach=0.0: [0]
        self.addCleanup(setattr, railways, "cells_near", cells)
        m1, h1 = self.run_order(True)
        m2, h2 = self.run_order(False)
        self.assertEqual(len(m1), len(m2))
        for (z1, g1), (z2, g2) in zip(m1, m2):
            np.testing.assert_array_equal(z1, z2, "the mesh's beds")
            np.testing.assert_array_equal(g1, g2)
        self.assertEqual(h1, h2, "roadshape's rail heads")


if __name__ == "__main__":
    unittest.main()
