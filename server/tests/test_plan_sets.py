"""The merged plan sets (grading.PlanPack, _Planner._plan_set's memo) in less memory: a pack's arrays packed and taken
back are the ones Rust made, to the bit, and grade the same heights; the memo keeps the last used sets, under one MB cap
over every planner of the process, and a shed drops them."""
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fast  # noqa: E402
import grading  # noqa: E402
import plansetmem  # noqa: E402
from test_grade_binned import random_plans  # noqa: E402

# a -0.0, NaNs of other bits than np.nan's (a sign, a payload, a signalling one), np.nan, 0.0
ODD = np.array([0x8000000000000000, 0xFFF8000000000000, 0x7FF8000000000001, 0x7FF0000000000001, 0x7FF8000000000000, 0],
               np.uint64).view(np.float64)
WHOLE = 1 << 40         # (PlanPack.WHOLE_MAX: every pack left as Rust made it)


def plans_of(seed, n):
    """n random plans, some widened, banked with odd values, drawn at their surface's width."""
    rng = np.random.default_rng(seed)
    plans = random_plans(rng, n, (0, 0, 500, 500))
    for p in plans:
        p.surface_width = bool(rng.random() < 0.2)
        if seed % 3 == 0 and rng.random() < 0.1:
            p.bank = rng.choice(np.r_[ODD, 0.03], len(p.xy))
        if seed % 3 == 1 and rng.random() < 0.3:
            grading.set_widen(p, rng.uniform(0, 3, len(p.xy)))
    return plans


class PackTest(unittest.TestCase):
    def assertBits(self, got, want, msg=None):
        self.assertEqual((got.dtype, got.shape), (want.dtype, want.shape), msg)
        self.assertEqual(got.tobytes(), want.tobytes(), msg)

    def made(self, fn, plans):
        """(what Rust handed PlanPack, the pack) of plans by fn, packed whatever its size."""
        seen = []
        keep = grading.PlanPack._keep
        with mock.patch.object(grading.PlanPack, "WHOLE_MAX", 0), \
                mock.patch.object(grading.PlanPack, "_keep", lambda s, got: seen.append(dict(got)) or keep(s, got)):
            pack = fn(plans)
        return seen[0], pack

    def test_the_arrays_come_back_to_the_bit(self):
        rng = np.random.default_rng(1)
        for seed in range(12):
            for n in (1, 3, 60):
                for fn in (grading.PlanPack, grading.merge_plan_set):
                    got, pack = self.made(fn, plans_of(seed, n))
                    ns = len(got["h"])
                    rows = np.flatnonzero(rng.random(ns) < rng.random())
                    i, j = sorted(int(v) for v in rng.integers(0, ns + 1, 2))
                    for k, v in got.items():
                        if k == "n":
                            continue
                        self.assertBits(np.asarray(getattr(pack, k)), v, k)
                        if k not in ("box", "s0"):
                            self.assertBits(pack.take(k, rows), v[rows], k)
                            self.assertBits(pack.take(k, slice(i, j)), v[i:j], k)

    def test_odd_values(self):
        # (each packed array with any share of odd rows, no row, every row; indices past int32 kept as they are)
        rng = np.random.default_rng(2)
        for trial in range(200):
            n = int(rng.integers(0, 50))
            got = {"n": 1, "h": np.zeros(n), "of": np.arange(n), "rk": rng.integers(-1, 2 ** (20 + trial % 2 * 20), n),
                   "nb": rng.integers(-1, 2 * n + 1, (n, 2))}
            for k, shape in (("cut", (n, 6)), ("abd", (n, 2)), ("ba", (n,)), ("bb", (n,)), ("width_delta", (n,))):
                v = got[k] = np.full(shape, grading.PlanPack._FILL[k])
                on = rng.random(shape) < rng.choice([0.0, 0.02, 0.3, 1.0])
                v[on] = rng.choice(np.r_[ODD, 1.5], int(on.sum()))
            pack = grading.PlanPack.__new__(grading.PlanPack)
            with mock.patch.object(grading.PlanPack, "WHOLE_MAX", 0):
                pack._keep(got)
            rows = np.flatnonzero(rng.random(n) < 0.4)
            for k, v in got.items():
                if k != "n":
                    self.assertBits(np.asarray(getattr(pack, k)), v, k)
                    self.assertBits(pack.take(k, rows), v[rows], k)

    def test_no_plans(self):
        x = np.array([0.0, 1.0])
        for plans in ([], [grading.Plan(np.array([[0.0, 0.0]]), np.array([1.0]), 4.0)]):
            for fn in (grading.PlanPack, grading.merge_plan_set):
                pack = fn(list(plans))
                self.assertEqual(pack.n, 0)
                self.assertIsNone(pack.near(-9.0, -9.0, 9.0, 9.0))
                self.assertBits(grading.grade_points(x, x, x, pack), x)
                self.assertGreaterEqual(pack.nbytes, 0)

    def test_a_packed_array_is_not_written(self):
        _got, pack = self.made(grading.PlanPack, plans_of(0, 60))
        with self.assertRaises(ValueError):
            pack.cut[0, 0] = 1.0            # (a copy: the write would be lost)
        self.assertIsNone(pack.take("no such array", slice(0, 1)))
        with self.assertRaises(AttributeError):
            pack.no_such_array

    def test_half_the_memory(self):
        rng = np.random.default_rng(4)
        plans = random_plans(rng, 200, (0, 0, 2000, 2000))
        for p in plans:         # (a town's: a road in fifty with a cutting, a bank or an abutment)
            if rng.random() > 0.02:
                p.cut, p.bank, p.abut = None, None, (False, False)
        got, pack = self.made(grading.PlanPack, plans)
        whole = sum(v.nbytes for v in got.values() if hasattr(v, "nbytes"))
        self.assertLess(pack.nbytes, 0.6 * whole)
        self.assertEqual(pack.nbytes, sum(v.nbytes for d in (pack.__dict__, pack._small) for v in d.values()
                                          if hasattr(v, "nbytes")))

    def test_a_small_pack_is_left_as_it_is(self):
        pack = grading.PlanPack(plans_of(0, 3))
        self.assertLess(len(pack.h), grading.PlanPack.WHOLE_MAX)
        self.assertFalse(pack._small)

    def test_the_same_heights(self):
        def ground(x, y):
            return 100.0 + 5.0 * np.sin(np.asarray(x) / 60.0) + 0.05 * np.asarray(y)

        def params(local):
            local.bt = grading.batter_params(local, ground)
            return True
        planner = SimpleNamespace(_batter_of=params)
        window = grading._Planner._batter_window
        rng = np.random.default_rng(5)
        for seed in range(9):
            plans = plans_of(seed, int(rng.choice([1, 8, 120])))
            with mock.patch.object(grading.PlanPack, "WHOLE_MAX", WHOLE):
                ref = grading.PlanPack(plans)
            _got, pack = self.made(grading.PlanPack, plans)
            for _ in range(12):
                w, n = ((4.0, 1), (30.0, 40), (150.0, 900), (700.0, 2500))[int(rng.integers(4))]
                c = rng.uniform(-50, 550, 2)
                x, y = c[0] + rng.uniform(-w, w, n), c[1] + rng.uniform(-w, w, n)
                b = ground(x, y)
                b[rng.random(n) < 0.03] = np.nan
                for binned in (True, False):
                    with mock.patch.object(grading, "GRADE_BINNED_ON", binned):
                        self.assertBits(grading.grade_points(x, y, b, pack, 0.02),
                                        grading.grade_points(x, y, b, ref, 0.02))
                lw, lr = window(planner, pack, x, y), window(planner, ref, x, y)
                self.assertEqual(set(lw.__dict__), set(lr.__dict__))
                self.assertBits(lw.nb, lr.nb)
                self.assertBits(grading.grade_points(x, y, b, pack, 0.02, lw),
                                grading.grade_points(x, y, b, ref, 0.02, lr))

    def test_the_window_s_rows_are_batter_window_s(self):
        # (the plans near looked at alone: the rows and links of batter.rs over the whole pack, across linked plans)
        rng = np.random.default_rng(6)
        for seed in range(6):
            got, pack = self.made(grading.merge_plan_set, plans_of(seed, 150))
            for _ in range(60):
                x, y = rng.uniform(-300, 800, 2)
                w = float(rng.choice([0.0, 64.0, 320.0, 3000.0]))
                box = (x, y, x + w, y + w) if rng.random() < 0.95 else (np.nan, y, np.nan, y + w)
                reach = float(rng.choice([1.0, 25.0]))
                want = fast._ef.batter_window(got["a"], got["b"], got["h"], got["of"], got["nb"], box, reach)
                for a, b in zip(pack.batter_rows(box, reach), want):
                    self.assertBits(a, b)


class Planner(grading._Planner):
    """A planner of made cells ({key: [(fid, Plan)]}), nothing fetched."""

    def __init__(self, cells):
        super().__init__(None, None, None)
        self.cells = cells


def pack_of(mb):
    return SimpleNamespace(nbytes=int(mb * 1e6))


class ShortPack:
    """plansetmem.Packed's stand-in for pack_of's: a quarter of the size, the same pack back."""
    SHARE = 1.0
    made, unpacked = [], []

    def __init__(self, pack):
        self.pack, self.nbytes = pack, int(self.SHARE * pack.nbytes)
        self.own = self.nbytes if self.SHARE < 1.0 else 0       # (nothing to shorten: all its arrays are the pack's)
        self.made.append(pack)

    def whole(self):
        self.unpacked.append(self.pack)
        return self.pack


class MemoTest(unittest.TestCase):
    def setUp(self):
        grading.clear_plan_sets()
        self.addCleanup(grading.clear_plan_sets)
        self.merged = []
        self.mb = 10

        def merge(plans):
            self.merged.append(plans[0].k)
            return pack_of(self.mb)
        # (made up packs, no arrays: never put in a short form here)
        for p in (mock.patch.object(grading, "merge_plan_set", merge), mock.patch.object(grading, "PLAN_SETS_MB", 1000),
                  mock.patch.object(plansetmem, "Packed", ShortPack)):
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def planner(n=40):
        return Planner({(14, 1, i): [("w%d" % i, SimpleNamespace(xy=np.array([[float(i), 0.0]]), k=i))]
                        for i in range(n)})

    def ask(self, pl, *cells):
        return pl._plan_set([(14, 1, c) for c in cells], False)

    def test_the_last_used_are_kept(self):
        pl = self.planner()
        with mock.patch.object(grading, "PLAN_SETS_MAX", 3):
            for c in (0, 1, 2):
                self.ask(pl, c)
            first = self.ask(pl, 0)         # (used again: 1 is the oldest now, not 0)
            self.ask(pl, 3)
            self.assertEqual(self.merged, [0, 1, 2, 3])
            self.assertIs(self.ask(pl, 0), first)
            self.ask(pl, 2)
            self.assertEqual(self.merged, [0, 1, 2, 3], "still kept")
            self.ask(pl, 1)
            self.assertEqual(self.merged, [0, 1, 2, 3, 1], "the least recently used one went")

    def test_one_cap_over_every_planner(self):
        # (two regions, of two stores: a late process makes a store per retry)
        a, b = self.planner(), self.planner()
        with mock.patch.object(grading, "PLAN_SETS_MB", 45):
            for c in (0, 1):
                self.ask(a, c)
            for c in (10, 11):
                self.ask(b, c)
            self.ask(a, 0)
            self.ask(b, 12)                 # (50 MB: the least recently used of both, a's 1, goes)
            self.assertEqual([len(p._plan_sets) for p in (a, b)], [1, 3])
            self.merged.clear()
            self.ask(a, 0), self.ask(b, 10), self.ask(b, 11), self.ask(b, 12)
            self.assertEqual(self.merged, [])
            self.ask(a, 1)
            self.assertEqual(self.merged, [1])
            self.mb = 200
            big = self.ask(b, 20)           # (over the cap alone: kept, its tile asks for it again and again)
            self.assertEqual([len(p._plan_sets) for p in (a, b)], [0, 1])
            self.assertIs(self.ask(b, 20), big)

    def test_a_place_left_behind_goes_first(self):
        """The cap full of an old place's short sets: the ones read in turn now are whole again after a while."""
        old, pl = self.planner(), self.planner()
        with mock.patch.object(ShortPack, "SHARE", 0.25), mock.patch.object(ShortPack, "unpacked", []), \
                mock.patch.object(grading, "PLAN_SETS_MB", 64), mock.patch.object(plansetmem, "HOT_MB", 45.0), \
                mock.patch.object(grading, "PLAN_SETS_OLD", 60):
            for c in range(3, 28):
                self.ask(old, c)
            self.assertGreater(len(old._plan_sets), 20)
            for _ in range(40):
                for c in range(3):
                    self.ask(pl, c)
            n = len(ShortPack.unpacked)
            for _ in range(20):
                for c in range(3):
                    self.ask(pl, c)
            self.assertEqual(len(ShortPack.unpacked), n, "no more unpacking")
            self.assertEqual(self.whole(pl), [True] * 3)
            self.assertLess(len(old._plan_sets), 20)
            self.assertGreater(len(old._plan_sets), 5, "no more than needed")

    @staticmethod
    def whole(pl):
        return [e.got is not None for e in pl._plan_sets.values()]

    def test_the_ones_not_read_lately_are_short(self):
        pl = self.planner()
        with mock.patch.object(ShortPack, "SHARE", 0.25), mock.patch.object(ShortPack, "made", []), \
                mock.patch.object(plansetmem, "HOT_MB", 25.0), mock.patch.object(grading, "PLAN_SETS_MB", 62):
            packs = [self.ask(pl, c)[1] for c in range(6)]
            self.assertEqual(self.whole(pl), [False] * 4 + [True] * 2, "the last 25 MB as they are")
            self.assertIs(self.ask(pl, 0)[1], packs[0])
            self.assertEqual(self.whole(pl), [False] * 4 + [True] * 2)
            for _ in range(3):
                for c in range(6):
                    self.ask(pl, c)
            self.assertEqual((self.merged, len(ShortPack.made)), (list(range(6)), 6), "each merged and packed once")
            for c in range(6, 26):              # (the last 10 + 2.5 a short one: 21 under 62 MB)
                self.ask(pl, c)
            self.assertEqual(len(pl._plan_sets), 21)
            self.assertEqual(self.whole(pl), [False] * 20 + [True], "shortened before any is dropped")
            self.assertLessEqual(sum(e.nbytes() for e in pl._plan_sets.values()), 62e6)

    def test_as_many_short_as_needed(self):
        pl = self.planner()
        with mock.patch.object(ShortPack, "SHARE", 0.25), mock.patch.object(grading, "PLAN_SETS_MB", 45), \
                mock.patch.object(plansetmem, "HOT_MB", 1000.0):
            for c in range(6):
                self.ask(pl, c)
            self.assertEqual(self.whole(pl), [False] * 2 + [True] * 4, "2 x 2.5 + 4 x 10 MB")

    def test_a_set_read_while_it_is_packed_stays_whole(self):
        pl = self.planner()
        real = ShortPack.__init__

        def init(short, pack):
            real(short, pack)
            if pack is packs[1]:
                self.ask(pl, 1)
        with mock.patch.object(ShortPack, "SHARE", 0.25), mock.patch.object(ShortPack, "__init__", init), \
                mock.patch.object(plansetmem, "HOT_MB", 1000.0):
            packs = [self.ask(pl, c)[1] for c in range(3)]
            with mock.patch.object(plansetmem, "HOT_MB", 25.0):
                self.ask(pl, 3)
            self.assertEqual({k[0][0]: e.got is not None for k, e in pl._plan_sets.items()},
                             {str((14, 1, c)): c in (1, 3) for c in range(4)}, "1, read meanwhile; 3, the last kept")

    def test_sets_that_come_while_others_are_packed_are_fitted_too(self):
        pl, other = self.planner(), self.planner()
        real, once = ShortPack.__init__, [True]

        def init(short, pack):
            real(short, pack)
            if once:
                once.clear()
                t = threading.Thread(target=lambda: [self.ask(other, c) for c in range(20, 26)], daemon=True)
                t.start()
                t.join(30)
        with mock.patch.object(ShortPack, "SHARE", 0.25), mock.patch.object(ShortPack, "__init__", init), \
                mock.patch.object(plansetmem, "HOT_MB", 25.0), mock.patch.object(grading, "PLAN_SETS_MB", 40):
            for c in range(6):
                self.ask(pl, c)
            self.assertEqual(len(pl._plan_sets) + len(other._plan_sets), 12, "none dropped: they fit short")
            self.assertLessEqual(sum(e.nbytes() for p in (pl, other) for e in p._plan_sets.values()), 40e6)

    def test_a_planner_gone_does_not_count(self):
        a, b = self.planner(), self.planner()
        self.mb = 30
        with mock.patch.object(grading, "PLAN_SETS_MB", 65):
            self.ask(b, 1), self.ask(a, 0)      # (a's the later read: counted still, b's would go for it)
            import gc
            import weakref
            gone = weakref.ref(a)
            del a                           # (the region far behind: PlanStore.planner)
            gc.collect()
            self.assertIsNone(gone())
            self.ask(b, 2)
            self.assertEqual(len(b._plan_sets), 2)

    def test_a_shed_drops_them_whoever_holds_the_planners(self):
        """clear_plan_sets (budget.register_shed) runs beside the jobs in the server's own process: it takes no
        planner's or store's lock, and the sets come back equal."""
        a, b = self.planner(), self.planner()
        self.ask(a, 0), self.ask(b, 1)
        done = []
        with a.lock, b.lock:
            t = threading.Thread(target=lambda: done.append(grading.clear_plan_sets()), daemon=True)
            t.start()
            t.join(10)
        self.assertEqual(done, [None], "no lock of theirs taken")
        self.assertEqual((a._plan_sets, b._plan_sets), ({}, {}))
        self.assertEqual(self.ask(a, 0)[0][0].k, 0)
        self.assertEqual(self.merged, [0, 1, 0])

    def test_many_threads(self):
        # (two planners' sets asked for and shed from several threads: no deadlock, each ask its own cells' plans)
        pls = [self.planner(), self.planner()]
        bad = []

        def work(seed):
            rng = np.random.default_rng(seed)
            try:
                for i in range(300):
                    c = int(rng.integers(8))
                    if self.ask(pls[int(rng.integers(2))], c)[0][0].k != c:
                        bad.append(c)
                    if i % 40 == seed:
                        grading.clear_plan_sets()
            except Exception as e:
                bad.append(e)
        with mock.patch.object(grading, "PLAN_SETS_MB", 65), mock.patch.object(grading, "PLAN_SETS_MAX", 5):
            ts = [threading.Thread(target=work, args=(s,), daemon=True) for s in range(6)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(60)
            self.assertFalse(any(t.is_alive() for t in ts))
        self.assertEqual(bad, [])
        self.assertLessEqual(sum(len(p._plan_sets) for p in pls), 6)

    def test_the_window_counts(self):
        pack = grading.PlanPack(plans_of(0, 40))
        n = pack.nbytes
        planner = SimpleNamespace(_batter_of=lambda local: setattr(local, "bt", grading.batter_params(
            local, lambda x, y: 0.0 * np.asarray(x))) or True)
        w = grading._Planner._batter_window(planner, pack, np.array([0.0, 500.0]), np.array([0.0, 500.0]))
        held = [v for v in (*w.bt, *w.__dict__.values()) if isinstance(v, np.ndarray)]
        self.assertEqual(pack.nbytes, n + sum(v.nbytes for v in held))
        self.assertFalse(hasattr(w, "cut"), "the slopes' own inputs are not held on")


class InTurnTest(unittest.TestCase):
    """The memo with real packs, half of them with packed arrays: 39 sets read in turn (a Yokohama tile's viaduct)."""
    N = 39

    def setUp(self):
        grading.clear_plan_sets()
        self.addCleanup(grading.clear_plan_sets)
        self.merged, real, cells, of = [], grading.merge_plan_set, {}, {}
        for c in range(self.N):
            plans = plans_of(c, 60)
            of.update((id(p), c) for p in plans)
            cells[(14, 1, c)] = [("w%d_%d" % (c, j), p) for j, p in enumerate(plans)]
        self.pl = Planner(cells)

        def merge(plans):
            self.merged.append(of[id(plans[0])])
            return real(plans)
        ns = sorted(len(real([p for _f, p in v]).h) for v in cells.values())
        for p in (mock.patch.object(grading, "merge_plan_set", merge), mock.patch.object(plansetmem, "HOT_MB", 1e6),
                  mock.patch.object(grading.PlanPack, "WHOLE_MAX", ns[self.N // 2])):
            p.start()
            self.addCleanup(p.stop)
        self.want = [self.bits(c) for c in range(self.N)]
        packs = [e.got[1] for e in self.sets()]
        self.assertEqual({bool(p._small) for p in packs}, {True, False})
        self.mb = sum(p.nbytes for p in packs) / 1e6
        grading.clear_plan_sets()
        self.merged.clear()
        for p in (mock.patch.object(plansetmem, "HOT_MB", 0.1 * self.mb),
                  mock.patch.object(grading, "PLAN_SETS_MB", 0.8 * self.mb)):
            p.start()
            self.addCleanup(p.stop)

    def bits(self, c):
        pack = self.pl._plan_set([(14, 1, c)], False)[1]
        return [np.asarray(getattr(pack, k, 0)).tobytes()
                for k in (*grading.PlanPack._SEG, "abd", "of", "nb", "box", "s0", "width_delta", "probe_half")]

    def sets(self):
        return list(self.pl._plan_sets.values())

    def test_each_merged_once(self):
        for _ in range(4):
            for c in range(self.N):
                self.assertEqual(self.bits(c), self.want[c])
        self.assertEqual(self.merged, list(range(self.N)))
        self.assertGreater(sum(e.got is None for e in self.sets()), 25)
        self.assertLessEqual(sum(e.nbytes() for e in self.sets()), 0.8e6 * self.mb)

    def test_many_threads_and_sheds(self):
        bad = []

        def work(seed):
            rng = np.random.default_rng(seed)
            try:
                for i in range(150):
                    c = int(rng.integers(self.N))
                    if self.bits(c) != self.want[c]:
                        bad.append(c)
                    if i % 50 == 10 * seed:
                        grading.clear_plan_sets()
            except Exception as e:
                bad.append(e)
        ts = [threading.Thread(target=work, args=(s,), daemon=True) for s in range(5)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(120)
        self.assertFalse(any(t.is_alive() for t in ts))
        self.assertEqual(bad, [])
        self.assertFalse(grading._PLAN_SETS_FIT.locked())
        for c in range(3):
            self.bits(c)
        self.assertLessEqual(sum(e.nbytes() for e in self.sets()), 0.8e6 * self.mb)


if __name__ == "__main__":
    unittest.main()
