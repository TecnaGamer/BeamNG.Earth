"""The vegetation species kernels (native/earthfast/src/species.rs: earthfast.species_groups, conifer_share,
conifer_odds, veteran_oaks, open_groups, coast_palms), called directly with hashed inputs (PR #1545, slice B: the
kernels land before vegetation.py's wrappers, which read the maps and come with slice D, whose own tests read the maps
for real). The inputs come from integer hashes (not numpy's generators, whose streams may change between versions) and
cover every Koppen class, biome and realm, the rules' ecoregion sets, NaN map shares, heights above the sea and without,
and batches both under and over 64 trees. The digests are of the kernels' outputs: a changed digest is a changed rule
(bump vegetation.VERSION with it once the wrappers exist). Record them with BNGE_UPDATE_GOLDEN=1 on the release binaries
of BOTH platforms (the same bits on Linux and Windows: GitHub #1169); a binary of 702 or newer without the kernels fails
here, only an older one skips."""
import hashlib
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402

SPECIES_VERSION = 702       # (lib.rs VERSION with species.rs; fast.SPECIES_ABI names the interface)
KERNELS = ("species_groups", "conifer_share", "conifer_odds", "veteran_oaks", "open_groups", "coast_palms")
UPDATE = os.environ.get("BNGE_UPDATE_GOLDEN") == "1"

# (lat0, lat1, lon0, lon1, step in degrees): the world, then the regions the rules are for
BOXES = ((-58, 72, -180, 180, 2.0), (35, 70, -10, 40, 0.5), (30, 45, 128, 146, 0.5), (25, 50, -125, -70, 0.5),
         (36, 44, -10, 4, 0.2), (-23, 23, -180, 180, 3.0), (-45, -20, 110, 155, 1.5), (-55, -30, -75, -55, 1.5))
GROUPS_IN = (0, 0, 0, 1, 1, 1, 2, 4, 5, 6, 7, 9, 10, 11, 26, 27, 28, 29, 30)
LAND_COVER = (10, 10, 10, 20, 30, 40, 50, 60, 80, 90, 95, 100)
# the eco_sets handed over (north conifer, Japan, Great Lakes, eucalypt plantations) and the IDs the rules name
ECO_SETS = [[701, 702, 703], [711, 712], [721, 722], [731, 732, 648]]
ECO_IDS = (0, 0, 0, 1, 89, 233, 596, 643, 648, 652, 785, 792, 800, 804, 834, 701, 702, 711, 721, 731, 732, 999)

# Filled from the 702 release binaries (BNGE_UPDATE_GOLDEN=1), Linux and Windows equal: FOR THE RUNNER.
GOLDEN = {}


def _u(seed, n):
    """n hashed floats in [0, 1) (splitmix64 of the index and the seed): the same on every machine and numpy."""
    with np.errstate(over="ignore"):
        z = np.arange(n, dtype=np.uint64) + np.uint64(seed) * np.uint64(0x9E3779B97F4A7C15)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        z = z ^ (z >> np.uint64(31))
    return (z >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def _pick(seed, n, values):
    v = np.asarray(values)
    return v[np.minimum((_u(seed, n) * len(v)).astype(np.int64), len(v) - 1)]


def _points():
    la, lo = [], []
    for a0, a1, o0, o1, st in BOXES:
        A, B = np.meshgrid(np.arange(a0, a1, st, dtype=np.float64), np.arange(o0, o1, st, dtype=np.float64),
                           indexing="ij")
        la.append(A.ravel())
        lo.append(B.ravel())
    return np.concatenate(la), np.concatenate(lo)


def _sea(lat, lon, deg):
    """The sea callback: a pure function of the point that differs inside one 0.0025 degree cell (so a read off the
    grid shows) and with deg."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    on_grid = np.abs(lat / 0.0025 - np.round(lat / 0.0025)) < 1e-6
    coarse = (np.floor(lat * 1e2) + np.floor(lon * 1e2) + np.floor(deg * 10)) % 3 == 0
    return (on_grid ^ coarse).astype(bool)


def _inputs(seed, per_point=3, elev_on=True, stand_on=True, alt_on=True):
    la, lo = _points()
    lat, lon = np.repeat(la, per_point), np.repeat(lo, per_point)
    # (off the grid points: a read on the MAP_Q grid differs from one at the point)
    lat = lat + 0.0011 * _u(seed * 100 + 90, lat.size)
    lon = lon + 0.0013 * _u(seed * 100 + 91, lon.size)
    return _args(seed, lat, lon, elev_on, stand_on, alt_on)


def _args(seed, lat, lon, elev_on=True, stand_on=True, alt_on=True):
    n = lat.size
    s = seed * 100
    f64 = np.float64
    group = _pick(s + 1, n, GROUPS_IN).astype(np.uint8)
    height = (1.0 + 34.0 * _u(s + 2, n)).astype(np.float32).astype(f64)
    lcls = _pick(s + 3, n, LAND_COVER).astype(np.uint8)
    koppen = _pick(s + 4, n, range(0, 31)).astype(np.int64)
    elev = (-5.0 + 2605.0 * _u(s + 5, n)) if elev_on else np.zeros(n)
    h = [_u(s + 10 + k, n) for k in range(6)]
    eco_raw = _pick(s + 20, n, ECO_IDS).astype(np.int64)
    eco = np.where(_u(s + 21, n) < 0.1, 785, eco_raw).astype(np.int64)     # (eco_med's fringe)
    bio = _pick(s + 22, n, range(1, 15)).astype(np.int64)
    realm = _pick(s + 23, n, range(1, 9)).astype(np.int64)
    cg = np.where(_u(s + 24, n) < 0.2, np.nan, _u(s + 25, n))
    tg = np.stack([_u(s + 30 + k, n) * 0.3 for k in range(7)], axis=1)
    tg[_u(s + 26, n) < 0.3] = np.nan                                       # (the genus map has no say)
    evb = _u(s + 27, n) * 0.5
    return dict(group=group, height=height, lat=np.ascontiguousarray(lat, f64), lon=np.ascontiguousarray(lon, f64),
                lcls=lcls, koppen=koppen, elev=np.ascontiguousarray(elev, f64), has_elev=bool(elev_on),
                u_broad=h[0], u_conifer=h[1], u_snag=h[2], u_palm=h[3], u_alt=h[4] if alt_on else h[2],
                u_stand=h[5] if stand_on else None, eco_raw=eco_raw, eco=eco, bio=bio, realm=realm,
                conifer_grid=cg, treegenus=np.ascontiguousarray(tg, f64), evergreen=evb, eco_sets=ECO_SETS, sea=_sea)


def _digest(a):
    a = np.ascontiguousarray(a)
    return f"{a.dtype.str}{list(a.shape)}:" + hashlib.sha256(a.tobytes()).hexdigest()[:24]


class SpeciesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ef = fast._ef
        if ef is None or getattr(ef, "VERSION", 0) < SPECIES_VERSION:
            raise unittest.SkipTest(f"earthfast {getattr(ef, 'VERSION', None)} predates species.rs "
                                    f"({SPECIES_VERSION}): {fast.REBUILD}")
        cls.seen = {}

    @classmethod
    def tearDownClass(cls):
        if UPDATE:
            print("\nGOLDEN = {")
            for k in sorted(cls.seen):
                print(f"    {k!r}: {cls.seen[k]!r},")
            print("}")

    def check(self, name, out):
        d = _digest(out)
        self.seen[name] = d
        if not UPDATE:
            self.assertIn(name, GOLDEN, "not recorded: BNGE_UPDATE_GOLDEN=1 on the 702 release binaries")
            self.assertEqual(d, GOLDEN[name], f"{name}: another output (a changed rule: see the module's notes)")

    def test_a_702_binary_has_the_kernels(self):
        # (F2: 702 or newer without them is a failure, never a skip)
        self.assertEqual(getattr(fast._ef, "SPECIES_ABI", None), fast.SPECIES_ABI)
        for name in KERNELS:
            self.assertTrue(callable(getattr(fast._ef, name, None)), name)

    def test_species_groups_world_grid(self):
        for elev_on, stand_on, alt_on in ((True, True, True), (False, True, False), (True, False, True)):
            out = fast._ef.species_groups(**_inputs(1, 3, elev_on, stand_on, alt_on))
            self.assertEqual(out.dtype, np.uint8)
            self.assertGreater(len(np.unique(out)), 20, "the grid reaches many of the species")
            self.check(f"species_groups elev={elev_on} stand={stand_on} alt={alt_on}", out)

    def test_species_groups_batch_sizes(self):
        full = _inputs(2, per_point=1)
        n_all = full["lat"].size
        for n in (1, 7, 63, 64, 65, 300):
            idx = np.argsort(_u(500 + n, n_all), kind="stable")[:n]
            sub = {k: (v[idx] if isinstance(v, np.ndarray) else v) for k, v in full.items()}
            self.check(f"species_groups subset {n}", fast._ef.species_groups(**sub))

    def test_one_tree_the_same_alone_and_in_a_batch(self):
        """F3 (Codex on PR #1545: 36.414 N 4.626 E, 0.50 vs 0.00): the town palms' sea flags were read at the point
        under 64 trees and at the MAP_Q grid point from 64 on, so a tree's group depended on the batch. A built
        Csa broadleaf candidate whose sea flag differs between its point and its grid point."""
        lat, lon = 36.4141, 4.6262
        self.assertNotEqual(bool(_sea(lat, lon, 0.2)), bool(_sea(round(lat / 0.0025) * 0.0025,
                                                                  round(lon / 0.0025) * 0.0025, 0.2)),
                            "precondition: the point and its grid point read differently")
        for n in (1, 64):
            a = _args(7, np.full(n, lat), np.full(n, lon), elev_on=False)
            a.update(group=np.zeros(n, np.uint8), lcls=np.full(n, 50, np.uint8), koppen=np.full(n, 8, np.int64),
                     u_palm=np.full(n, 0.12), eco_raw=np.zeros(n, np.int64), eco=np.zeros(n, np.int64),
                     bio=np.full(n, 4, np.int64), realm=np.full(n, 5, np.int64))
            out = fast._ef.species_groups(**a)
            self.assertEqual(len(set(out.tolist())), 1)
            if n == 1:
                alone = int(out[0])
            else:
                self.assertEqual(int(out[0]), alone, "a tree's group depends on the batch size")

    def test_genus_shape_checked_per_axis(self):
        # (P3: (7, n) has 7n items too; its rows were misread)
        a = _args(8, np.full(14, 50.0), np.full(14, 10.0))
        a["treegenus"] = np.ascontiguousarray(a["treegenus"].T)
        with self.assertRaisesRegex(ValueError, "treegenus"):
            fast._ef.species_groups(**a)

    def test_short_koppen_reply_is_a_value_error(self):
        # (P3: a reply shorter than the candidates panicked: PanicException, not an error the caller can handle)
        n = 8
        # (group, lat, lon, lcls, coast, u: coast_palms' six arrays before the callback; Codex slice B r1 P2: an
        # eighth argument made this a TypeError before the kernel ran)
        args = (np.zeros(n, np.uint8), np.full(n, 5.0), np.full(n, 10.0), np.full(n, 10, np.uint8),
                np.ones(n, bool), np.zeros(n))
        with self.assertRaisesRegex(ValueError, "coast_palms"):
            fast._ef.coast_palms(*args, lambda a, b: np.ones(len(a) - 1, np.int64))
        out = fast._ef.coast_palms(*args, lambda a, b: np.ones(len(a), np.int64))
        self.assertEqual(out.tolist(), [5] * n)

    def test_conifer_share_and_odds(self):
        a = _inputs(3)
        share = fast._ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"], ECO_SETS[0])
        self.check("conifer_share", share)
        self.check("conifer_share north=False", fast._ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], None,
                                                                       ECO_SETS[0]))
        self.check("conifer_odds", fast._ef.conifer_odds(share, a["height"], None))
        self.check("conifer_odds is_tree", fast._ef.conifer_odds(share, a["height"], a["u_broad"] < 0.8))
        self.check("conifer_odds no trees", fast._ef.conifer_odds(share, a["height"], np.zeros(share.size, bool)))

    def test_veteran_oaks_open_groups_coast_palms(self):
        a = _inputs(4)
        g = np.where(a["u_broad"] < 0.5, 27, 0).astype(np.uint8)
        self.check("veteran_oaks", fast._ef.veteran_oaks(g, a["height"], a["lat"], a["lcls"], a["u_conifer"],
                                                         a["u_snag"]))
        self.check("open_groups", fast._ef.open_groups(g, a["u_palm"] < 0.3))
        g = np.where(a["u_alt"] < 0.5, 0, 10).astype(np.uint8)

        def koppen(la, lo):
            return np.ascontiguousarray(_pick(9, len(la), range(0, 31)), np.int64)
        self.check("coast_palms", fast._ef.coast_palms(g, a["lat"], a["lon"], a["lcls"], a["u_snag"] < 0.2,
                                                       a["u_palm"], koppen))

    def test_any_memory_order_reads_the_same(self):
        """Codex slice B r1 P2: a Fortran-order genus array (a valid (n, 7) array) was read in memory order, its rows
        misread (one tree's spruce another's pine); a strided view was refused. Any layout reads the logical values."""
        a = _inputs(5)
        want = fast._ef.species_groups(**a)
        f = dict(a, treegenus=np.asfortranarray(a["treegenus"]))
        np.testing.assert_array_equal(fast._ef.species_groups(**f), want, "Fortran-order treegenus")
        s = dict(a, lat=np.repeat(a["lat"], 2)[::2], u_conifer=np.repeat(a["u_conifer"], 2)[::2])
        self.assertFalse(s["lat"].flags.c_contiguous)
        np.testing.assert_array_equal(fast._ef.species_groups(**s), want, "strided views")
        # (Codex's witness: two European conifers, all Picea, u_conifer 0.5: spruces both, whatever the layout)
        b = _args(11, np.full(2, 60.0), np.full(2, 20.0), elev_on=False, stand_on=False)
        tg = np.zeros((2, 7))
        tg[:, 1] = 1.0
        b.update(group=np.full(2, 1, np.uint8), lcls=np.full(2, 10, np.uint8), koppen=np.full(2, 26, np.int64),
                 u_conifer=np.full(2, 0.5), u_snag=np.ones(2), eco_raw=np.zeros(2, np.int64),
                 eco=np.zeros(2, np.int64), treegenus=tg)
        c_order = fast._ef.species_groups(**b)
        np.testing.assert_array_equal(fast._ef.species_groups(**dict(b, treegenus=np.asfortranarray(tg))), c_order)

    def test_odd_bool_bytes_read_as_true(self):
        """Codex slice B r1 P2: numpy's bool arrays can hold bytes other than 0 and 1 (a view over uint8): numpy
        counts them true; Rust's bool cannot hold them (undefined behaviour). The kernels read any nonzero byte as
        true: the inputs (open_, is_tree, coast) and the sea callback's reply."""
        raw = np.array([0, 2, 255, 1, 128, 0, 64, 3], np.uint8)
        odd, norm = raw.view(bool), raw != 0
        n = raw.size
        g = np.full(n, 0, np.uint8)
        np.testing.assert_array_equal(fast._ef.open_groups(g, odd), fast._ef.open_groups(g, norm))
        share, h = np.full(n, 0.5), np.linspace(2.0, 30.0, n)
        np.testing.assert_array_equal(fast._ef.conifer_odds(share, h, odd), fast._ef.conifer_odds(share, h, norm))
        cp = (np.zeros(n, np.uint8), np.full(n, 5.0), np.full(n, 10.0), np.full(n, 10, np.uint8))

        def kop(a, b):
            return np.ones(len(a), np.int64)
        np.testing.assert_array_equal(fast._ef.coast_palms(*cp, odd, np.zeros(n), kop),
                                      fast._ef.coast_palms(*cp, norm, np.zeros(n), kop))
        self.assertEqual(fast._ef.coast_palms(*cp, odd, np.zeros(n), kop).tolist(),
                         [5 if b else 0 for b in norm], "every nonzero byte a coast")
        a = _inputs(6)

        def sea_odd(lat, lon, deg):
            return np.where(_sea(lat, lon, deg), 2, 0).astype(np.uint8).view(bool)
        np.testing.assert_array_equal(fast._ef.species_groups(**dict(a, sea=sea_odd)), fast._ef.species_groups(**a))

    def _isolated(self, body):
        """Run body in a Python of its own: a kernel that aborts the process (a panic inside numpy's extern "C" borrow
        release, a failed allocation) shows here as a nonzero exit, not as the end of this test run. Returns stdout."""
        here = Path(__file__).resolve().parent
        code = ("import sys, warnings\n"
                f"sys.path[:0] = [{str(here.parent)!r}, {str(here)!r}]\n"
                "warnings.simplefilter('ignore')\n"
                "import numpy as np\nimport fast\nimport test_species as T\nef = fast._ef\n") + textwrap.dedent(body)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                           cwd=str(here.parent))
        self.assertEqual(r.returncode, 0, f"the kernel's process ended with {r.returncode}: {r.stderr[-3000:]}")
        return r.stdout

    def test_callback_changing_an_input_array(self):
        """Codex slice B r1 P1: the kernels held numpy borrows of their inputs while the Python callbacks ran; a
        callback that changes a borrowed array's dtype in place (its strides 8 -> 1) made the borrow's release miss
        its key: a panic inside numpy's extern "C" release, the process aborted. The kernels own copies of their
        inputs before any callback: the callback's change neither aborts nor changes the result."""
        out = self._isolated("""
            n = 8
            u = np.zeros(n)
            def koppen(a, b):
                u.dtype = np.uint8              # (the caller's u, under the kernel)
                return np.ones(len(a), np.int64)
            g = ef.coast_palms(np.zeros(n, np.uint8), np.full(n, 5.0), np.full(n, 10.0), np.full(n, 10, np.uint8),
                               np.ones(n, bool), u, koppen)
            print("coast_palms", g.tolist())
            lat, lon = 36.4141, 4.6262
            a = T._args(7, np.full(1, lat), np.full(1, lon), elev_on=False)
            a.update(group=np.zeros(1, np.uint8), lcls=np.full(1, 50, np.uint8), koppen=np.full(1, 8, np.int64),
                     u_palm=np.full(1, 0.12), eco_raw=np.zeros(1, np.int64), eco=np.zeros(1, np.int64),
                     bio=np.full(1, 4, np.int64), realm=np.full(1, 5, np.int64))
            want = ef.species_groups(**a).tolist()
            calls = []
            def sea(la, lo, deg):
                calls.append(deg)
                for k in ("lat", "u_palm", "group", "koppen", "treegenus"):
                    a[k].dtype = np.uint8       # (every input the kernel reads after the callback)
                return T._sea(la, lo, deg)
            a["sea"] = sea
            got = ef.species_groups(**a).tolist()
            print("species_groups", got == want, len(calls) > 0)
        """)
        self.assertIn("coast_palms " + str([5] * 8), out)
        self.assertIn("species_groups True True", out)

    def test_huge_id_sequences_are_refused(self):
        """Codex slice B r1 P1: north_ids and eco_sets were converted by PyO3's Vec extraction, which reserves the
        sequence's reported length first: a 48-byte Python object claiming 2**57 items asked for an exbibyte (the
        process aborts on the failed allocation). The ID lists are bounded lists or tuples: anything else, or longer,
        is a TypeError or ValueError before any allocation."""
        out = self._isolated("""
            class Huge:
                def __len__(self):
                    return 1 << 57
                def __getitem__(self, i):
                    if i >= (1 << 57):
                        raise IndexError(i)
                    return 0
            a = T._inputs(3)
            n = 50
            a = {k: (v[:n] if isinstance(v, np.ndarray) else v) for k, v in a.items()}
            calls = {
                "conifer_share Huge": lambda: ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"],
                                                               Huge()),
                "conifer_share long": lambda: ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"],
                                                               list(range(100000))),
                "eco_sets inner Huge": lambda: ef.species_groups(**dict(a, eco_sets=[Huge(), [], [], []])),
                "eco_sets outer Huge": lambda: ef.species_groups(**dict(a, eco_sets=Huge())),
                "eco_sets long": lambda: ef.species_groups(**dict(a, eco_sets=[[1], [2], [3], list(range(100000))])),
                "eco_sets three": lambda: ef.species_groups(**dict(a, eco_sets=[[1], [2], [3]])),
            }
            for name, call in calls.items():
                try:
                    call()
                    print(name, "accepted")
                except (TypeError, ValueError) as e:
                    print(name, "refused", type(e).__name__)
            print("tuples", ef.conifer_share(a["conifer_grid"], a["lat"], a["lon"], a["eco_raw"], (701, 702)).size)
        """)
        for name in ("conifer_share Huge", "conifer_share long", "eco_sets inner Huge", "eco_sets outer Huge",
                     "eco_sets long", "eco_sets three"):
            self.assertIn(name + " refused", out, out)
        self.assertIn("tuples 50", out)

    def test_inputs_are_fixed(self):
        # (the hashes themselves: a change here, not in the rules, would move every digest above)
        self.assertEqual(_digest(_u(1, 1000)), "<f8[1000]:" + GOLDEN_U)


GOLDEN_U = 'c7c35df565d046261d90238b'


if __name__ == "__main__":
    unittest.main()
