"""tunnelrec.py (tunnel plan T1): the record's sections as TunnelProfiles stages them, and its hole rule on a block."""
import os
import sys
import unittest
from collections import namedtuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np

import tunnelrec

Spec = namedtuple("Spec", "width cls")


class TunnelRecordTest(unittest.TestCase):
    def test_runs_share_their_end_samples(self):
        self.assertEqual(tunnelrec._runs([1, 1, 2, 2, 2, 0, 0, 2]), [(0, 1, 1), (1, 4, 2), (4, 6, 0), (6, 7, 2)])
        self.assertEqual(tunnelrec._runs([2, 2, 2]), [(0, 2, 2)])

    def test_a_portal_is_never_lifted_onto_the_plans_approach(self):
        # (631: the plans' first stage 5.5 m over the record's portal (Moscow): the floor stays, the approach is dug)
        self.assertEqual(tunnelrec.portal_ground(143.4, 138.0), 138.0)
        self.assertEqual(tunnelrec.portal_ground(137.0, 138.0), 137.0)     # (a drop onto the approach stays)
        self.assertTrue(np.isnan(tunnelrec.portal_ground(float("nan"), 138.0)))
        self.assertEqual(tunnelrec.portal_ground(137.0, float("nan")), 137.0)

    def test_holes_only_at_a_portal_and_never_under_deep_ground(self):
        # a 100 m tube along +x from its portal at x = 0 into a hill rising 1 m per metre; a 1 m lattice from -20 m
        n = 141
        xs = -20.0 + np.arange(n)
        u = np.tile(np.maximum(xs, 0.0), (n, 1))          # u[iy, ix]
        mask = np.zeros((n, n), bool)
        part = ("t.0#0", Spec(7.0, "primary"), np.array([[0.0, 0.0], [100.0, 0.0]]), np.array([0.0, 0.0]), 0.0)
        rest = tunnelrec.holes(mask, u, -20.0, -20.0, 1.0, [part], {}, {"t.0#0": (30.0, 0.0)})
        self.assertEqual(rest, [])
        iy, ix = np.nonzero(mask)
        self.assertTrue(len(ix) > 0)
        x, y = xs[ix], -20.0 + iy
        self.assertTrue((x >= -1.0).all() and (x <= 8.0).all(), sorted(set(x)))
        self.assertTrue((np.abs(y + 0.5) <= 6.0).all(), sorted(set(y)))
        # a part the record has no holes for: left to the legacy rule
        other = ("u.0#0",) + part[1:]
        self.assertEqual(tunnelrec.holes(np.zeros((n, n), bool), u, -20.0, -20.0, 1.0, [other], {}, {}), [other])


class TwinFloors(unittest.TestCase):
    def test_twin_record_floors_at_one_height_end_on_one_seam(self):
        # (636) two bores' floors 7 m apart, 9 m wide, at one height (the record holds twins at one floor: the Caldecott
        # Tunnel): a record's floors are cut on the seam between them (one owner per lane point); legacy tunnel floors
        # are left as they were
        import roadmesh

        def chunk(y, rec):
            c = {"m": "road_asphalt_2lane", "w": 9.0, "tl": 0, "p": 0, "deck": True, "fixed": True, "tunnel": True,
                 "fid": f"t{y}", "n": [[float(x), y, 10.0] for x in range(0, 101, 10)]}
            if rec:
                c["rec"] = True
            return c

        def reach(rec):
            rb = [(r, c) for r, c in roadmesh.ribbon_pairs([chunk(0.0, rec), chunk(7.0, rec)]) if r[5] is not None]
            out = roadmesh.trim_overlaps(rb, (), None, coplanar=True)
            (l0, r0, *_), _c0 = out[0]
            (l1, r1, *_), _c1 = out[1]
            return float(max(l0[:, 1].max(), r0[:, 1].max())), float(min(l1[:, 1].min(), r1[:, 1].min()))
        a, b = reach(True)
        self.assertAlmostEqual(a, 3.5, places=3)
        self.assertAlmostEqual(b, 3.5, places=3)
        a, b = reach(False)
        self.assertGreater(a, 4.4)
        self.assertLess(b, 2.6)


class RecordEnds(unittest.TestCase):
    """(695, tq259, Codex r238c #1 / d259 A) tunnelrec._ends: a part end is a portal iff it owns a record portal (owner
    feature, owner point at the end, not a gap mouth); every other end is a joint. No distance or facing inference."""

    A = np.array([[0.0, 0.0], [100.0, 0.0]])            # ends at (100, 0) going east
    B_PERP = np.array([[100.0, 0.0], [100.0, 100.0]])   # starts at A's end going north

    @staticmethod
    def m(x, y, reach, f, of=None, ox=None, oy=None, inner=False):
        return (x, y, 1.0, 0.0, reach, f, f if of is None else of, x if ox is None else ox, y if oy is None else oy, inner)

    def test_cases(self):
        E = tunnelrec._ends
        own = self.m(100.0, 0.0, 30.0, "a")
        # a lone part: an end owning no record portal is a joint, the one owning one its portal with its reach
        self.assertEqual(E([self.A], ["a"], []), [(None, None)])
        self.assertEqual(E([self.A], ["a"], [own]), [(None, 30.0)])
        # a perpendicular part of another feature sharing the end: the portal stays A's, B's start is a joint
        self.assertEqual(E([self.A, self.B_PERP], ["a", "b"], [own]), [(None, 30.0), (None, None)])
        # not A's: a gap mouth, another feature's owner, an owner point past OWN_M (even with the mouth itself at the
        # end: the owner names the end), a mouth of A's feature owned by another feature
        for m in [self.m(100.0, 0.0, 30.0, "a", inner=True), self.m(100.0, 0.0, 30.0, "b"),
                  self.m(100.0, 0.0, 30.0, "a", ox=100.0 - tunnelrec.OWN_M - 0.01),
                  self.m(100.0, 0.0, 30.0, "a", of="b")]:
            self.assertEqual(E([self.A], ["a"], [m]), [(None, None)], m)
        self.assertEqual(E([self.A], ["a"], [self.m(100.0, 0.0, 30.0, "b", of="a")]), [(None, 30.0)],
                         "the owner feature decides, not the feature at the mouth")
        self.assertEqual(E([self.A], ["a"], [self.m(100.0, 0.0, 30.0, "a", ox=100.0 - tunnelrec.OWN_M + 0.01)]), [(None, 30.0)])
        # nearest owner wins, ties the first
        near, far = self.m(100.0, 0.0, 12.0, "a", ox=100.2), self.m(100.0, 0.0, 30.0, "a", ox=100.5)
        self.assertEqual(E([self.A], ["a"], [far, near]), [(None, 12.0)])
        t1, t2 = self.m(100.0, 0.0, 12.0, "a", oy=0.3), self.m(100.0, 0.0, 30.0, "a", oy=-0.3)
        self.assertEqual(E([self.A], ["a"], [t1, t2]), [(None, 12.0)])
        self.assertEqual(E([self.A], ["a"], [t2, t1]), [(None, 30.0)])

    def test_whole_invariant_over_random_networks(self):
        """For random networks and portals (brute force): an end's answer is the reach of the nearest mouth (ties the
        first) that is not inner, whose owner feature is the part's and whose owner point is within OWN_M, else None;
        other parts never change a part's answer (no joint inferred from a nearby end); adding gap mouths or mouths
        owned by other features changes nothing; reordering mouths changes nothing when no two tie."""
        rng = np.random.default_rng(2595)
        E = tunnelrec._ends
        for trial in range(400):
            n = int(rng.integers(1, 5))
            pts = rng.choice([0.0, 1.0, 50.0], (n, 2, 2)) + rng.choice([0.0, 0.3, 3.0], (n, 2, 2))
            lines = [np.array(p) for p in pts]
            feats = [str(rng.choice(["a", "b"])) for _ in range(n)]
            ms = []
            for k in range(int(rng.integers(0, 5))):
                c = lines[int(rng.integers(0, n))][int(rng.integers(0, 2))] + rng.choice([0.0, 0.25, 0.7, 2.0], 2)
                ms.append((float(c[0]) + 9.0, float(c[1]), 1.0, 0.0, float(10 + k), str(rng.choice(["a", "b"])),
                           str(rng.choice(["a", "b"])), float(c[0]), float(c[1]), bool(rng.random() < 0.25)))
            got = E(lines, feats, ms)
            for i, ln in enumerate(lines):
                for e in (0, 1):
                    p = ln[-1] if e else ln[0]
                    best = None
                    for m in ms:
                        dd = float(np.hypot(m[7] - p[0], m[8] - p[1]))
                        if not m[9] and m[6] == feats[i] and dd < tunnelrec.OWN_M and (best is None or dd < best[0]):
                            best = (dd, m[4])
                    self.assertEqual(got[i][e], None if best is None else best[1], (trial, i, e))
                self.assertEqual(E([ln], [feats[i]], ms)[0], got[i], "another part never changes a part's ends")
            noise = [(m[0], m[1], m[2], m[3], 99.0, m[5], "c", m[7], m[8], m[9]) for m in ms] + \
                    [m[:9] + (True,) for m in ms]
            self.assertEqual(E(lines, feats, ms + noise), got)
            self.assertEqual(E(lines, feats, noise + ms), got)

    def test_solve_reads_only_owned_ends(self):
        """solve's portal test (hand-over, portals, holes, the joints it returns) goes through _ends: no distance-only
        joint, no stub rule, no nearest-portal-of-the-feature lookup for a part end."""
        import inspect
        src = inspect.getsource(tunnelrec.solve)
        # (695, tq259: _prep decides each end (_decide: _ends) for builds() and solve() alike; round 12, the cut:
        # nothing that held a joint is left)
        self.assertIn("_decide(", inspect.getsource(tunnelrec._prep))
        self.assertIn("_ends(", inspect.getsource(tunnelrec._decide))
        self.assertFalse(hasattr(tunnelrec, "_seams"))
        self.assertNotIn("roadsys_tunnel_mouths", src)
        for gone in ("JOIN_M", "_joints", "STUB_M", "PORTAL_FACE_COS"):
            self.assertNotIn(gone, src)
        for gone in ("_joints", "_groups", "_joint_mouths", "_joint_floors", "_free_ends"):
            self.assertFalse(hasattr(tunnelrec, gone), gone)
        import roads
        self.assertFalse(hasattr(roads, "observed_end"))


class FillAndGaps(unittest.TestCase):
    """(695, tq259) _fill, and (round 13) no portal INSIDE a part: a part with a daylight gap is the legacy solve
    (LoneBore.test_no_gap_portal_inside_a_part), so solve frames a part's owned ends and nothing else."""

    OUT = (0.0, 0.0, -1.0, 0.0, 20.0, "a", "a", 0.0, 0.0, False)
    END = (104.0, 0.0, 1.0, 0.0, 14.0, "a", "a", 104.0, 0.0, False)
    GAP = (95.0, 0.0, 1.0, 0.0, 12.0, "a", "a", 0.0, 0.0, True)       # (inner: owner point the range's far end)

    def test_fill(self):
        """(own pass after r259c) _fill: a leading 255 is its run's (2 before a lid was a zero-length tube section
        holding the start's portal), a first vertex of another covered kind than the second takes the second's."""
        F = lambda *k: tunnelrec._fill([np.array(k)])[0].tolist()
        self.assertEqual(F(255, 1, 1, 255), [1, 1, 1, 1])
        self.assertEqual(F(255, 255, 0, 2, 255), [0, 0, 0, 2, 2])
        self.assertEqual(F(255, 255), [2, 2])
        self.assertEqual(F(1, 2, 2), [2, 2, 2])
        self.assertEqual(F(2, 1, 0), [1, 1, 0])
        self.assertEqual(F(2, 0, 1), [2, 0, 1])
        self.assertEqual(F(0, 2, 1), [0, 2, 1])
        self.assertEqual([s for s in tunnelrec._runs(F(255, 1, 1, 0)) if s[2] and s[0] == s[1]], [])

    def test_solve_frames_only_the_owned_ends(self):
        """solve end to end: one part, a lid 0..50 going on as a tube to 104, a record gap mouth lying at 95 (another
        range's: nothing of this part reads daylight): the owned portals' 20 m and 14 m holes and frames at 0 and 104,
        the hand-over at both; the section boundary at 50 and the gap mouth at 95: no frame, no hole. The same part
        with daylight from 95 on (round 12 framed the gap mouth there) is not built."""
        from types import SimpleNamespace
        from unittest import mock
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        A = np.array([[0.0, 0.0], [50.0, 0.0], [95.0, 0.0], [99.0, 0.0], [104.0, 0.0]])
        key = ("a", 0)
        kinds = np.array([1, 1, 2, 2, 2])
        per = [("a", None, np.zeros(5), kinds, np.full(5, 20.0))]
        pool = {key: (Spec(7.0, "primary"), A)}
        frame = SimpleNamespace(geodetic_to_enu=lambda la, lo, z: (None, None, np.asarray(z, np.float64)))
        store = SimpleNamespace(frame=frame, raw=None, _ground=lambda xy: np.full(len(xy), 30.0),
                                _ends_ground=lambda q: np.zeros(len(q)),
                                _road_caps=lambda xy, floor, th, ups, m, w, ground: (None, ups),
                                _observed_heights=lambda k, pool, xy: None)
        mouths = [self.OUT, self.END, self.GAP]
        self.assertTrue(tunnelrec._decide([A], ["a"], [np.array([2, 2, 2, 0, 0])], [self.OUT, self.GAP], False)[2])
        own, fill, free = tunnelrec._decide([A], ["a"], [kinds], mouths)
        self.assertEqual((own, free), ([(20.0, 14.0)], []))
        seen = []
        real = fast._ef.roadsys_end_lifts
        with mock.patch.object(tunnelrec, "_prep", lambda *a, **k: ([key], [(np.zeros(5), np.zeros(5))], [A], [None], per,
                                                                   mouths, own, fill)), \
                mock.patch.object(fast._ef, "roadsys_end_lifts", lambda pl, eg, *a: (seen.append(list(eg)), real(pl, eg, *a))[1]):
            out = tunnelrec.solve(store, {key}, pool)
        floor, secs, subs, holes = out[key]
        self.assertEqual((secs, holes), ([(0, 1, 1), (1, 4, 2)], {0: (20.0, 0.0), 1: (0.0, 14.0)}))
        self.assertEqual((subs[0][3], subs[1][3]), ((True, False), (False, True)))
        self.assertTrue(np.isfinite(seen[0][0][0]) and np.isfinite(seen[0][0][1]))


class RecordHasNoJoints(unittest.TestCase):
    """(695, tq259 round 12, Codex r259d-roadfix F1-F4: THE CUT) The record path has no joints: tunnelrec builds a
    network only when it is exactly ONE pool part whose ends are over JOIN_M apart and whose every covered end owns
    the record's outer portal; every other network is the legacy solve, whole. So nothing after _decide (the joint
    floors, the lift's nodes, roads._tie_beside in _chain_solve, the staged frames and holes, the mesh's clip) can
    move or split a joint: there is none. The whole invariant, on the networks of the round-4 generator (network: a
    main tunnel with up to two record gaps, seams 0..24 m from a gap
    mouth, gaps, lids, a perpendicular part, a loop, 255s, ends 0 / 0.3 / 0.9 m apart, directions, list orders,
    measured floors):
      multi: a network of two parts or more is never built, in any list order (builds() and solve() read _decide);
      solo:  each part alone, when built, through roads.TunnelProfiles._solve and then the real roads._tie_beside
             (what _chain_solve publishes): the published floor is the solved one bit for bit; the lift is given the
             part's own points, a target exactly at each owned end; a covered section has a length; a hole exactly
             where a frame is; a frame exactly at an owned end and next to a daylight section; a covered part end
             always has its frame and its own portal's reach as its hole."""

    L = 190.0

    def network(self, rng):
        L = self.L
        s1 = float(rng.choice([60.0, 95.5]))
        seams = [s1] + ([s1 + float(rng.choice([3.0, 5.0, 8.0, 30.0, 60.0]))] if rng.random() < 0.5 else [])
        offs = [0.0, 0.5, -0.5, 0.99, -0.99, 1.01, -1.01, 4.0, -4.0, 12.0, -12.0, 24.0, -24.0]
        gaps = []
        for s in seams:
            if rng.random() < 0.8:
                m = s + float(rng.choice(offs + [float(rng.uniform(0.0, 24.0)) * float(rng.choice([-1.0, 1.0]))] * 4))
                ln = float(rng.choice([0.3, 2.0, 5.0, 12.0, 40.0]))
                g = (m, m + ln) if rng.random() < 0.5 else (m - ln, m)
                if g[0] > 6.0 and g[1] < L - 6.0 and all(g[1] < o[0] - 0.2 or g[0] > o[1] + 0.2 for o in gaps):
                    gaps.append(g)
        gaps.sort()
        bounds = sorted(b for g in gaps for b in g)
        at_b = {b: bool(rng.integers(2)) for b in bounds}             # (a vertex at a mouth's station reads either)
        lids = [bool(rng.random() < 0.3) for _ in range(len(gaps) + 1)]

        def kind(x):
            out = np.zeros(len(x), np.int64)
            for j, v in enumerate(x):
                n = sum(1 for g in gaps if v > g[1] + 1e-9)             # (the covered run's index)
                cov = 1 if lids[min(n, len(lids) - 1)] else 2
                inside = any(g[0] + 1e-9 < v < g[1] - 1e-9 for g in gaps)
                on = [b for b in bounds if abs(v - b) <= 1e-9]
                out[j] = 0 if inside else ((cov if at_b[on[0]] else 0) if on else cov)
            return out

        def verts(x0, x1):
            xs = [x0]
            while x1 - xs[-1] > 6.0:
                xs.append(xs[-1] + float(rng.choice([0.5, 1.0, 4.0, 6.0])))
            if x1 - xs[-1] < 0.5 and len(xs) > 1:
                xs.pop()
            return np.array(xs + [x1])
        feats = [str(rng.choice(["a", "b"])) for _ in range(len(seams) + 1)]
        cuts = [0.0] + seams + [L]
        parts, main = [], []
        for n in range(len(cuts) - 1):
            x0 = cuts[n] + (float(rng.choice([0.0, 0.0, 0.3, 0.9])) if n else 0.0)
            x = verts(x0, cuts[n + 1])
            k = kind(x)
            if n == len(cuts) - 2 and rng.random() < 0.15:
                k[-1] = 255                                            # (a hair past its run's end)
            parts.append([feats[n], np.column_stack((x, np.zeros(len(x)))), k])
            main.append(len(parts) - 1)

        def feat_at(v):
            n = sum(1 for s in seams if v > s)
            c = [feats[n]] + ([feats[n + 1]] if n < len(seams) and abs(v - seams[n]) < 1.0 else []) + \
                ([feats[n - 1]] if n > 0 and abs(v - seams[n - 1]) < 1.0 else [])
            return str(rng.choice(c))
        mouths = [(0.0, 0.0, -1.0, 0.0, 20.0, feats[0], feats[0], 0.0, 0.0, False),
                  (L, 0.0, 1.0, 0.0, 20.0, feats[-1], feats[-1], L, 0.0, False)]
        for b in bounds:
            mouths.append((b, 0.0, 1.0, 0.0, 12.0, feat_at(b), feats[0], 0.0, 0.0, True))
        marks = {"main": [0.0, L] + bounds}
        extra = str(rng.choice(["none", "none", "perp", "perp", "perp", "loop"]))
        if extra == "perp":
            mode = str(rng.choice(["cov", "day", "cov_gap", "gap_cov", "cov_unowned"]))
            y = verts(0.0, 40.0)
            mt = float(rng.choice([4.0, 6.5, 20.0]))
            k = {"cov": np.full(len(y), 2), "cov_unowned": np.full(len(y), 2), "day": np.zeros(len(y), np.int64),
                 "cov_gap": np.where(y < mt, 2, 0), "gap_cov": np.where(y > mt, 2, 0)}[mode].astype(np.int64)
            x0 = s1 + float(rng.choice([0.0, 0.0, 0.3, 0.9]))
            parts.append(["t", np.column_stack((np.full(len(y), x0), y)), k])
            if mode in ("cov", "gap_cov"):
                mouths.append((x0, 40.0, 0.0, 1.0, 15.0, "t", "t", x0, 40.0, False))
            if mode in ("cov_gap", "gap_cov"):
                mouths.append((x0, mt, 0.0, 1.0, 9.0, "t", "t", x0, 40.0, True))
        elif extra == "loop":
            k = [np.full(4, 2), np.zeros(4, np.int64), np.array([2, 2, 2, 0]), np.array([0, 2, 2, 2])][int(rng.integers(4))]
            d = float(rng.choice([0.0, 0.3]))
            parts.append(["t", np.array([[s1, 0.0], [s1 + 8.0, -15.0], [s1 - 8.0, -15.0], [s1 + d, 0.0]]), k])
        for n, p in enumerate(parts):
            if rng.random() < 0.5:
                p[1], p[2] = p[1][::-1].copy(), p[2][::-1].copy()
        meas = [rng.choice([None, None, -3.0, -5.0]) for _ in parts]
        road = None
        if any(lids) and bounds and rng.random() < 0.7:               # (a ground road over a lid's mouth)
            bx = float(rng.choice(bounds)) + float(rng.choice([-3.0, 3.0]))
            road = np.array([[bx, -30.0], [bx, 30.0]])
        return dict(parts=[(f, ln, k, m) for (f, ln, k), m in zip(parts, meas)], mouths=mouths, marks=marks, main=main,
                    ends_z=float(rng.choice([0.0, -1.0])), road=road)

    @staticmethod
    def decide(parts, mouths):
        return tunnelrec._decide([ln for _f, ln, _k, _m in parts], [f for f, _ln, _k, _m in parts],
                                 [k for _f, _ln, k, _m in parts], mouths, False)

    def test_multi_part_networks_are_the_legacy_solve(self):
        rng = np.random.default_rng(25957)
        built = []
        for trial in range(1500):
            net = self.network(rng)
            n = len(net["parts"])
            if n < 2:
                continue
            for order in (list(range(n)), list(range(n))[::-1]):
                if not self.decide([net["parts"][o] for o in order], net["mouths"])[2]:
                    built.append(trial)
        self.assertEqual(len(built), 0, f"{len(built)} multi-part networks built by the record; first trials {built[:5]}")

    def test_codex_r259d_probes_are_the_legacy_solve(self):
        cov = lambda n: np.full(n, 2)
        m = lambda x, y, reach, f, inner=False, o=None: (x, y, 1.0, 0.0, reach, f, f, *(o or (x, y)), inner)
        A = np.array([[0.0, 0.0], [50.0, 0.0], [100.0, 0.0]])
        D = tunnelrec._decide
        # F1: two parts meeting at an exactly equal joint; two parts 0.4 m apart side by side (roads._tie_beside)
        B = np.array([[100.0, 0.0], [150.0, 0.0], [200.0, 0.0]])
        self.assertTrue(D([A, B], ["a", "b"], [cov(3), cov(3)], [m(0.0, 0.0, 20.0, "a"), m(200.0, 0.0, 20.0, "b")])[2])
        S = A + [0.0, 0.4]
        self.assertTrue(D([A, S], ["a", "b"], [cov(3), cov(3)], [m(0.0, 0.0, 20.0, "a"), m(100.0, 0.0, 20.0, "a"),
                                                                  m(0.0, 0.4, 20.0, "b"), m(100.0, 0.4, 20.0, "b")])[2])
        # F2: an owned portal whose end another part's end meets 0 / 0.70 m off (the lift's node, the snapped rep)
        for off in (0.0, 0.70, 0.99, 1.4, 1.9):
            C = np.array([[100.0 + off, 0.0], [100.0 + off, 60.0]])
            self.assertTrue(D([A, C], ["a", "c"], [cov(3), cov(2)], [m(0.0, 0.0, 20.0, "a"), m(100.0, 0.0, 20.0, "a")])[2], off)
        # F3: a joint's gap portal (one covered arm, daylight arms) with two arms' gap mouths 2 m and 12 m
        E = np.array([[100.0, 0.0], [103.0, 0.0], [160.0, 0.0]])
        F = np.array([[100.0, 0.0], [100.0, 4.0], [100.0, 60.0]])
        self.assertTrue(D([A, E, F], ["a", "e", "f"], [cov(3), np.zeros(3, np.int64), np.zeros(3, np.int64)],
                          [m(0.0, 0.0, 20.0, "a"), m(100.0, 0.0, 2.0, "e", True), m(100.0, 4.0, 12.0, "f", True)])[2])
        # a loop: one part whose ends are one place under any of the readers' radii (0.75 / 1 / 1.5 / 2 m)
        for d in (0.0, 0.3, 0.9, 1.4, 1.9):
            loop = np.array([[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [d, 0.0]])
            self.assertTrue(D([loop], ["a"], [cov(4)], [m(0.0, 0.0, 20.0, "a"), m(d, 0.0, 20.0, "a")])[2], d)
        # a covered end owning no portal is free whether or not anything meets it; a daylight end needs none
        self.assertEqual(D([A], ["a"], [cov(3)], [m(0.0, 0.0, 20.0, "a"), m(100.0, 0.0, 20.0, "a")])[2], [])
        self.assertEqual(D([A], ["a"], [cov(3)], [m(0.0, 0.0, 20.0, "a")])[2], [(0, 1)])
        self.assertEqual(D([A], ["a"], [np.zeros(3, np.int64)], [])[2], [])
        # (round 13) daylight and cover in one part: a portal inside the part, the legacy solve
        self.assertTrue(D([A], ["a"], [np.array([2, 2, 0])], [m(0.0, 0.0, 20.0, "a")])[2])

    def solo(self, net, idx):
        """None (the legacy solve) or True: part idx of net as a network of its own, every check of the docstring."""
        from types import SimpleNamespace
        from unittest import mock
        import threading
        import fast
        import roads
        import roadsys
        import roadz
        f, ln, k, meas = net["parts"][idx]
        dec = self.decide([net["parts"][idx]], net["mouths"])
        own, fill, free = dec[0], dec[1], dec[2]
        if free:
            return None
        key = (f, idx)
        per = [(f, None, np.zeros(len(ln)), k, np.full(len(ln), 20.0))]
        pool = {key: (Spec(7.0, "primary"), ln)}
        got = ([key], [(ln[:, 0].copy(), ln[:, 1].copy())], [ln], [None], per, net["mouths"], own, fill)
        frame = SimpleNamespace(enu_to_geodetic=lambda x, y, z: (np.asarray(x, np.float64), np.asarray(y, np.float64), z),
                                geodetic_to_enu=lambda la, lo, z: (la, lo, np.asarray(z, np.float64) + 0.0 * np.asarray(la)))
        tp = object.__new__(roads.TunnelProfiles)
        tp.frame, tp.raw, tp.ends, tp._drowned, tp._tls = frame, None, None, {}, threading.local()
        tp._ground = lambda xy: np.full(len(xy), 10.0)
        tp._ends_ground = lambda q: np.full(len(q), net["ends_z"])
        tp._mark_drowned = lambda comp, pool: None
        tp._hw = {"g": 3.5}
        ground = {"g": [net["road"]]} if net["road"] is not None else {}
        seen = []
        real = fast._ef.roadsys_end_lifts

        def lifts(plist, ends_g, *a):
            seen.append(([np.array(p[0]) for p in plist], list(ends_g)))
            return real(plist, ends_g, *a)
        with mock.patch.object(tunnelrec, "_prep", lambda *a, **k: got), mock.patch.object(roadsys, "TUNNELS", True), \
                mock.patch.object(roadz, "PROVIDER", SimpleNamespace(
                    enabled=True, observed=lambda _fr, xy, _hw, _lv, _nm: None if meas is None else np.full(len(xy), meas))), \
                mock.patch.object(fast._ef, "roadsys_end_lifts", lifts):
            floors = tp._solve([key], pool, ground)
        self.assertEqual(len(floors), 1)
        floor = np.asarray(floors[0], np.float64)
        self.assertTrue(np.isfinite(floor).all())
        # past _solve: _chain_solve's _tie_beside publishes the solved floor, bit for bit
        tied = roads._tie_beside([ln], [floor], [pool[key][0]], [meas is not None])
        self.assertEqual(np.asarray(tied[0], np.float64).tobytes(), floor.tobytes(), "published is not solved")
        # the lift: one part, its own points, a target exactly at each owned end
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0][0]), 1)
        self.assertEqual(seen[0][0][0].tobytes(), np.ascontiguousarray(ln[:, :2], np.float64).tobytes(), "the lift's points")
        for e in (0, 1):
            self.assertEqual(bool(np.isfinite(seen[0][1][0][e])), own[0][e] is not None)
        secs, subs, _uw, hol = tp._tls.staged[key]
        last = len(ln) - 1
        for n, (a, b, kd) in enumerate(secs):
            if not kd:
                continue
            self.assertGreater(b, a, "a covered section of zero length")
            for e, at in ((0, a), (1, b)):
                self.assertEqual(hol[n][e] > 0, bool(subs[n][3][e]), "a hole exactly where a frame is")
                if at in (0, last) and (n == 0 if e == 0 else n == len(secs) - 1):
                    pe = 1 if at else 0
                    self.assertTrue(subs[n][3][e], "a covered part end without a frame")
                    self.assertIsNotNone(own[0][pe])
                    self.assertEqual(hol[n][e], own[0][pe], "a part end's hole is its own portal's reach")
                else:
                    day = (n > 0 and secs[n - 1][2] == 0) if e == 0 else (n + 1 < len(secs) and secs[n + 1][2] == 0)
                    self.assertEqual(bool(subs[n][3][e]), day, "inside a part: a frame exactly next to daylight")
        return True

    def test_solo_parts_publish_what_they_solve(self):
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        rng = np.random.default_rng(25957)
        built = fails = 0
        errs = []
        for trial in range(600):
            net = self.network(rng)
            for idx in range(len(net["parts"])):
                try:
                    built += self.solo(net, idx) is not None
                except AssertionError as ex:
                    fails += 1
                    if len(errs) < 4:
                        f, ln, k, m = net["parts"][idx]
                        errs.append(f"trial {trial} part {idx} {(f, ln[[0, -1]].tolist(), k.tolist(), m)}: {ex}")
        # (round 13: a part with a gap is cut, most of the generator's built parts had one: lone covered parts, lids
        # and tubes mixed, 255s at the ends, reversed, measured, a road over a lid's mouth, both ends owned)
        lone = 0
        for trial in range(200):
            x = np.r_[0.0, np.cumsum(rng.choice([0.5, 1.0, 4.0, 6.0, 30.0], int(rng.integers(2, 9))))] + 3.0
            k = np.full(len(x), 2, np.int64)
            for _ in range(int(rng.integers(0, 3))):
                i0 = int(rng.integers(0, len(x)))
                k[i0:i0 + int(rng.integers(1, 4))] = 1
            if rng.random() < 0.3:
                k[-1] = 255
            if rng.random() < 0.3:
                k[0] = 255
            ln = np.column_stack((x, np.zeros(len(x))))
            mouths = [(float(x[0]), 0.0, -1.0, 0.0, 20.0, "a", "a", float(x[0]), 0.0, False),
                      (float(x[-1]), 0.0, 1.0, 0.0, 14.0, "a", "a", float(x[-1]), 0.0, False)]
            if rng.random() < 0.5:
                ln, k = ln[::-1].copy(), k[::-1].copy()
            road = None
            if rng.random() < 0.5:
                bx = float(rng.choice(x)) + float(rng.choice([-3.0, 3.0]))
                road = np.array([[bx, -30.0], [bx, 30.0]])
            net = dict(parts=[("a", ln, k, rng.choice([None, None, -3.0, -5.0]))], mouths=mouths,
                       ends_z=float(rng.choice([0.0, -1.0])), road=road)
            if float(x[-1] - x[0]) <= tunnelrec.JOIN_M:
                self.assertIsNone(self.solo(net, 0))
                continue
            try:
                lone += self.solo(net, 0) is not None
            except AssertionError as ex:
                fails += 1
                if len(errs) < 4:
                    errs.append(f"lone {trial} {(ln[[0, -1]].tolist(), k.tolist())}: {ex}")
        self.assertEqual(fails, 0, f"{fails} solo parts; first: " + " || ".join(errs))
        self.assertGreater(built, 50, "the record builds these (a fallback is no answer here)")
        self.assertGreater(lone, 150, "every lone covered part is built")


class LoneBore(unittest.TestCase):
    """(tq259 round 13, Codex r259f-roadfix F1-F4: THE FURTHER CUT) The record builds only a LONE BORE: one part that
    on the MAP ITSELF (the tunnel parts of every cell round its line, read by tunnelrec._alone from the cells, not
    from the resolver's comp / pool) has no other tunnel part within twin reach of its line and does not come back
    onto itself; covered from end to end (no gap portal inside a part); and whose mesh chunks take a portal only at
    the section's own end, by provenance. The whole invariant per finding:
      F1 a part with a continuation at a seam is never alone, whatever the resolver kept, in any ask order;
      F2 a part 0.8 m beside it, a spur's end on an interior vertex, a line folding back: never alone; _alone agrees
         with a brute-force distance on random maps, a copy of the part itself never counts;
      F3 no pair of twin_tunnels has a record member, no part loses its tube next to a record part;
      F4 over every tile of a cut plane a record section has exactly one portal per mouthed end, on a chunk end
         that IS that end."""

    SP = Spec(7.0, "primary")

    @staticmethod
    def rs(width=7.0):
        """The mesher's spec (roads.Spec: roads._tunnel_chunks reads kind, cls and the rest; tunnelrec only width / cls)."""
        import roads
        return roads.Spec(float(width), "paved", True, "primary")

    class Map:
        """A store whose cells give every tunnel part touching them, whole (as the map's cells do: roads unclipped)."""

        def __init__(self, parts):
            from types import SimpleNamespace
            self.parts, self.asked = parts, []
            self.frame = SimpleNamespace(enu_to_geodetic=lambda x, y, z: (np.asarray(y, np.float64) / 111000.0,
                                                                         np.asarray(x, np.float64) / 111000.0, z),
                                         geodetic_to_enu=lambda la, lo, z: (np.asarray(lo, np.float64) * 111000.0,
                                                                            np.asarray(la, np.float64) * 111000.0,
                                                                            np.asarray(z, np.float64) + 0.0 * np.asarray(la, np.float64)))

        def cells(self, line):
            import mapcells
            line = np.asarray(line, np.float64)[:, :2]
            if len(line) < 2:
                pts = line
            else:
                s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(line, axis=0).T))]
                t = np.unique(np.r_[np.arange(0.0, s[-1], 1.0), s[-1]])
                pts = np.column_stack((np.interp(t, s, line[:, 0]), np.interp(t, s, line[:, 1])))
            la, lo, _ = self.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            return {str(c) for c in mapcells.cells_of(la, lo)}

        def _cell_entries(self, ck):
            self.asked.append(str(ck))
            return ([(k, (v[0], v[1], 0.0, 0, len(v[1]))) for k, v in sorted(self.parts.items(), key=str)
                     if str(ck) in self.cells(v[1])], [])

    def setUp(self):
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")

    def alone(self, parts, key, pool_keys=None):
        st = self.Map(parts)
        pool = {k: parts[k] for k in (pool_keys if pool_keys is not None else [key])}
        return tunnelrec._alone(st, key, pool), st

    def test_f1_a_seam_part_is_never_alone_whatever_the_resolver_kept(self):
        L = lambda *p: np.array(p, np.float64)
        A, B = ("a", 0), ("b", 0)
        for a, b in ((L([0, 0], [100, 0]), L([100, 0], [200, 0])),
                     (L([0, 0], [6000, 0]), L([6000, 0], [6100, 0])),          # (the seam cells away from A's start)
                     (L([0, 0], [6000, 0]), L([6000.4, 0.3], [9000, 500]))):
            parts = {A: (self.SP, a), B: (self.SP, b)}
            # the resolver's cap kept A alone, or gave both; B asked first or A: the map decides, the same each time
            got = [self.alone(parts, k, pk)[0] for k, pk in ((A, [A]), (B, [B]), (A, [A, B]), (B, [A, B]), (B, [B]), (A, [A]))]
            self.assertEqual(got, [False] * 6)
            self.assertTrue(self.alone({A: (self.SP, a)}, A)[0], "the map without B: alone")
        # a part beside the middle of a 6 km segment (no vertex of A near it, cells away from A's ends)
        a = L([0, 0], [6000, 0])
        x = L([3000, 8], [3100, 8])
        ok, st = self.alone({A: (self.SP, a), B: (self.SP, x)}, A)
        self.assertFalse(ok)
        self.assertTrue(st.cells(x) <= set(st.asked), "every cell round the line is read")
        self.assertTrue(self.alone({A: (self.SP, a), B: (self.SP, x + [0.0, 40.0])}, A)[0])

    def test_f2_a_joint_the_pool_missed(self):
        L = lambda *p: np.array(p, np.float64)
        A, B = ("a", 0), ("b", 0)
        a = L([0, 0], [50, 0], [100, 0])
        for name, x in (("0.8 m beside its end", L([100.8, 0], [200, 0])),
                        ("an approach 0.8 m to the side", L([100, 0.8], [200, 30])),
                        ("a spur's end on an interior vertex", L([50, 0], [50, 60])),
                        ("a spur's end on a segment's middle", L([25, 0], [25, -60])),
                        ("crossing, no vertex near", L([70, -500], [70, 500])),
                        ("a twin 9.5 m beside", L([0, 9.5], [100, 9.5])),
                        ("one point of a part", L([60, 1.0]))):
            self.assertFalse(self.alone({A: (self.SP, a), B: (self.SP, x)}, A)[0], name)
        self.assertFalse(self.alone({A: (self.SP, a), B: (None, L([0, 5], [100, 5]))}, A)[0], "a width unknown")
        self.assertFalse(self.alone({A: (None, a)}, A)[0], "its own width unknown")
        # itself: a leg returning within 0.5 m of the start 40 m along the line (Codex r259f F4's folded part), a
        # hairpin whose legs' tubes overlap, a crossing of itself; a bend, a wide hairpin and short segments are fine
        for name, ln, want in (("folded onto its start", L([0, 0], [20, 0], [20, 0.4], [0.3, 0.4], [-30, 0.4]), False),
                               ("hairpin, legs 6 m apart", L([0, 0], [80, 0], [83, 3], [80, 6], [0, 6]), False),
                               ("crossing itself", L([0, 0], [100, 0], [100, 50], [50, 50], [50, -50]), False),
                               ("a 0.2 m loop, too small for the samples", L([0, 0], [49.934, 0], [49.903, 0.054], [29.871, -34.694], [9.871, -80]), False),
                               ("a right angle", L([0, 0], [100, 0], [100, 100]), True),
                               ("hairpin, legs 60 m apart", L([0, 0], [200, 0], [230, 30], [200, 60], [0, 60]), True),
                               ("1 m segments on an arc", np.column_stack((60 * np.sin(np.arange(0, 120) / 60.0),
                                                                           60 - 60 * np.cos(np.arange(0, 120) / 60.0))), True),
                               ("a doubled vertex", L([0, 0], [50, 0], [50, 0], [100, 0]), True)):
            self.assertEqual(self.alone({A: (self.SP, ln)}, A)[0], want, name)
        # a copy of the part itself under another key (cells' copies differ by up to 0.33 m) never counts; a shorter
        # copy (clipped) or another feature on the same line does
        cp = a + np.array([[0.2, -0.3], [-0.1, 0.25], [0.3, 0.1]])
        self.assertTrue(self.alone({A: (self.SP, a), ("a", 7): (self.SP, cp)}, A)[0])
        self.assertFalse(self.alone({A: (self.SP, a), ("a", 7): (self.SP, cp[:2])}, A)[0])
        self.assertFalse(self.alone({A: (self.SP, a), ("z", 0): (self.SP, cp)}, A)[0])

    def test_f2_alone_is_the_brute_force_distance(self):
        import roadmesh
        rng = np.random.default_rng(25913)
        seen = {True: 0, False: 0}

        def dense(ln):
            s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(ln, axis=0).T))]
            t = np.unique(np.r_[np.arange(0.0, s[-1], 0.1), s[-1]])
            return np.column_stack((np.interp(t, s, ln[:, 0]), np.interp(t, s, ln[:, 1])))

        def line(p, h, n):
            pts = [p]
            for _ in range(n):
                h += float(rng.uniform(-0.6, 0.6))
                pts.append(pts[-1] + float(rng.uniform(20.0, 400.0)) * np.array([np.cos(h), np.sin(h)]))
            return np.array(pts)
        for trial in range(300):
            a = line(rng.uniform(-3000, 3000, 2), float(rng.uniform(0, 6.28)), int(rng.integers(1, 5)))
            wa = float(rng.choice([4.0, 7.0, 14.0]))
            parts = {("a", 0): (Spec(wa, "primary"), a)}
            da, want = dense(a), True
            for n in range(int(rng.integers(0, 4))):
                at = da[int(rng.integers(len(da)))]
                off = float(rng.choice([0.0, 0.8, 3.0, 8.0, 11.0, 15.0, 22.0, 39.0, 60.0, 900.0, 5000.0]))
                ang = float(rng.uniform(0, 6.28))
                x = line(at + off * np.array([np.cos(ang), np.sin(ang)]), ang + float(rng.uniform(-1.5, 1.5)), int(rng.integers(1, 4)))
                wx = float(rng.choice([4.0, 7.0, 14.0]))
                dx = dense(x)
                d = min(float(np.hypot(*(dx - p).T).min()) for p in da[::5]) if len(da) < 40000 else None
                d = float(min(np.hypot(*(dx[:, None, :] - da[None, ::3, :]).reshape(-1, 2).T).min(), 1e9)) if d is None else d
                r = (wa + wx) / 2 + 2 * roadmesh.TUNNEL_SHOULDER + 1.0 + tunnelrec.ALONE_MARGIN_M
                if abs(d - r) < 0.6:
                    want = None if want is not False else False        # (inside the samples' band: either)
                elif d < r:
                    want = False
                parts[("x", n)] = (Spec(wx, "primary"), x)
            got = self.alone(parts, ("a", 0))[0]
            if want is not None:
                self.assertEqual(got, want, (trial, {k: v[1].tolist() for k, v in parts.items()}))
                seen[want] += 1
        self.assertGreater(min(seen.values()), 40, seen)

    def parts3(self):
        # Codex r259f F3: a 12 m part 9 m beside a 100 m bore that goes on into a third part
        z = lambda n: np.full(n, 10.0)
        s = ("s.0#0", self.rs(), np.array([[2.0, 6.0], [14.0, 6.0]]), z(2), 0.0)
        b = ("l.0#0", self.rs(), np.array([[0.0, 0.0], [100.0, 0.0]]), z(2), 0.0)
        c = ("m.0#0", self.rs(), np.array([[100.0, 0.0], [160.0, 20.0]]), z(2), 0.0)
        return [s, b, c]

    def test_f3_a_part_beside_another_is_not_alone(self):
        parts = self.parts3()
        m = {("s", 0): (self.SP, parts[0][2]), ("l", 0): (self.SP, parts[1][2]), ("m", 0): (self.SP, parts[2][2])}
        self.assertFalse(self.alone(m, ("s", 0))[0], "the 12 m part is not alone: not the record's")
        self.assertFalse(self.alone(m, ("l", 0))[0])

    def test_f3_the_mesher_never_pairs_a_record_part(self):
        """(the belt; no tunnelrec._alone here: fails on its own on a mesher that pairs a record part with a legacy one)"""
        from unittest import mock
        import roads
        import roadsys
        parts = self.parts3()

        class T:
            holes = {"s.0#0": (5.0, 5.0)}

            def parts(self, cells, exact):
                return parts
        with mock.patch.object(roadsys, "TUNNELS", True):
            # (belt: even were it the record's, the mesher never pairs a record part, so no part loses its tube)
            self.assertEqual(roads.twin_tunnels(parts, set(T.holes)), [])
            ch = roads._tunnel_chunks(T(), [], (-50.0, -50.0, 300.0, 300.0))
            self.assertFalse([c["fid"] for c in ch if c.get("no_tube")], "a floor without its tube")
            rng = np.random.default_rng(2593)
            for trial in range(200):
                ps = []
                for n in range(int(rng.integers(2, 6))):
                    x0, y0, ln = float(rng.uniform(0, 60)), float(rng.choice([0.0, 6.0, 9.5, 12.0, 30.0])), float(rng.choice([8.0, 12.0, 60.0, 220.0]))
                    ps.append((f"w{n}.0#0", self.rs(float(rng.choice([7.0, 9.0]))), np.array([[x0, y0], [x0 + ln, y0]]),
                               np.full(2, 10.0), 0.0))
                rec = {p[0] for p in ps if rng.random() < 0.5}
                for i, j, _mid, _w in roads.twin_tunnels(ps, rec):
                    self.assertFalse({ps[i][0], ps[j][0]} & rec, (trial, "a record part in a pair"))
        # off (the default) and legacy pairs: as before
        self.assertEqual(len(roads.twin_tunnels(parts[:2])), 1)

    def tiles(self, sec, mouth, box_of):
        """The record section's floor chunks of every tile (box_of: the tiles' boxes), through the real
        roads._tunnel_chunks (portals.fit and the paint are the consumers: passed through)."""
        from unittest import mock
        import portals
        import roadmarkings
        import roads
        import roadsys

        class T:
            holes = {"r.0#0": (20.0, 20.0)}

            def parts(self, cells, exact):
                return [("r.0#0", LoneBore.rs(), sec, np.full(len(sec), 10.0), 0.0)]

            def mouth(self, fid):
                return mouth

            def portal_ups(self, fid):
                return (1.25, 2.5)

            def cap_m(self, fid):
                return (3.0, 4.0)

            def height(self, fid):
                return 5.0
        out = []
        with mock.patch.object(roadsys, "TUNNELS", True), mock.patch.object(portals, "fit", lambda mod, tn, cells, ch, parts: ch), \
                mock.patch.object(roadmarkings, "paint", lambda ch: ch):
            for box in box_of:
                out += [c for c in roads._tunnel_chunks(T(), [], box) if c.get("tunnel") and c.get("deck")]
        return out

    def check_portals(self, sec, mouth, chunks, note):
        # (a chunk's nodes are the mesh's: millimetres, roads._chunk)
        ends = tuple(np.array([round(float(v), 3) for v in p[:2]]) for p in (sec[0], sec[-1]))
        got = [[], []]
        for c in chunks:
            n = np.asarray(c["n"], np.float64)
            for at, on in zip((0, -1), c["portal"]):
                if on:
                    e = [k for k in (0, 1) if np.array_equal(n[at, :2], ends[k])]
                    self.assertTrue(e, (note, "a portal on a chunk end that is no section end", n[at, :2].tolist()))
                    # (a chunk's start is the section's start, its end the section's end: never the far end's flag)
                    k = 0 if at == 0 else 1
                    self.assertTrue(np.array_equal(n[at, :2], ends[k]), (note, "the other end's portal"))
                    got[k].append(c)
                    self.assertEqual(c["portal_up"][0 if at == 0 else 1], (1.25, 2.5)[k], note)
                    self.assertEqual(c["cap_m"][0 if at == 0 else 1], (3.0, 4.0)[k], note)
        self.assertEqual([len(g) for g in got], [int(bool(mouth[0])), int(bool(mouth[1]))], (note, "one portal per mouthed end"))

    def test_f4_a_record_portal_is_the_sections_own_end(self):
        L = lambda *p: np.array(p, np.float64)
        big = 1e4
        # Codex r259f F4: a tile cut 0.2 m before the section's sole portal (three ends were fitted)
        sec = L([0, 0], [60, 0])
        # (60.0 / 0.0: the cut ON an end: the tile beyond it gets a piece of no length, which takes no portal)
        for cut in (59.8, 59.6, 0.2, 0.45, 30.0, 60.0, 0.0):
            ch = self.tiles(sec, (False, True), [(-big, -big, cut, big), (cut, -big, big, big)])
            self.check_portals(sec, (False, True), ch, ("cut", cut))
            ch = self.tiles(sec, (True, True), [(-big, -big, cut, big), (cut, -big, big, big)])
            self.check_portals(sec, (True, True), ch, ("cut2", cut))
        # a folded part: the returning leg passes 0.3 m from the start 40 m farther along, in one tile and cut there
        fold = L([0, 0], [20, 0], [20, 0.3], [-20, 0.3])
        for boxes in ([(-big, -big, big, big)], [(-big, -big, 0.1, big), (0.1, -big, big, big)],
                      [(-big, -big, -0.2, big), (-0.2, -big, big, big)]):
            self.check_portals(fold, (True, False), self.tiles(fold, (True, False), boxes), ("fold", boxes))
            self.check_portals(fold, (True, True), self.tiles(fold, (True, True), boxes), ("fold2", boxes))
        # a section shorter than 0.5 m: each end its own flag
        tiny = L([0, 0], [0.3, 0])
        for m in ((True, False), (False, True), (True, True)):
            self.check_portals(tiny, m, self.tiles(tiny, m, [(-big, -big, big, big)]), ("tiny", m))
        # a section whose clipped end is not its last point's bits (the clip gives p + (q - p) * 1): its end portal all
        # the same, whole and cut
        odd = L([28.149, -46.359], [-13.053, 2.009])
        self.assertFalse(np.array_equal(odd[0] + (odd[1] - odd[0]) * 1.0, odd[1]))
        for boxes in ([(-big, -big, big, big)], [(-big, -big, 0.0, big), (0.0, -big, big, big)]):
            self.check_portals(odd, (True, True), self.tiles(odd, (True, True), boxes), ("odd bits", boxes))
        # random sections on random tile grids
        rng = np.random.default_rng(25914)
        for trial in range(120):
            n = int(rng.integers(2, 6))
            h, pts = float(rng.uniform(0, 6.28)), [rng.uniform(-50, 50, 2)]
            for _ in range(n - 1):
                h += float(rng.choice([0.0, 0.3, -0.3, 3.0, 1.5]))
                pts.append(pts[-1] + float(rng.choice([0.3, 0.45, 5.0, 40.0, 90.0])) * np.array([np.cos(h), np.sin(h)]))
            sec = np.array(pts)
            size = float(rng.choice([16.0, 64.0, 256.0]))
            ox, oy = (float(v) for v in rng.uniform(0, size, 2))
            if rng.random() < 0.5:          # (a tile edge 0.2 m inside an end)
                ox = float(sec[int(rng.choice([0, -1]))][0]) + 0.2
            lo, hi = sec.min(0) - 1.0, sec.max(0) + 1.0
            i0, i1 = int(np.floor((lo[0] - ox) / size)), int(np.floor((hi[0] - ox) / size))
            j0, j1 = int(np.floor((lo[1] - oy) / size)), int(np.floor((hi[1] - oy) / size))
            boxes = [(ox + i * size, oy + j * size, ox + (i + 1) * size, oy + (j + 1) * size)
                     for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)]
            mouth = (bool(rng.integers(2)), bool(rng.integers(2)))
            self.check_portals(sec, mouth, self.tiles(sec, mouth, boxes), (trial, sec.tolist(), size, ox, oy))

    def test_no_gap_portal_inside_a_part(self):
        """(M2) a part with a daylight vertex and a covered one is the legacy solve (cut_gap): a frame is an owned
        outer end, nothing else; _gap_reach is gone."""
        A = np.array([[0.0, 0.0], [50.0, 0.0], [95.0, 0.0], [99.0, 0.0], [104.0, 0.0]])
        out0 = (0.0, 0.0, -1.0, 0.0, 20.0, "a", "a", 0.0, 0.0, False)
        out1 = (104.0, 0.0, 1.0, 0.0, 20.0, "a", "a", 104.0, 0.0, False)
        gap = (95.0, 0.0, 1.0, 0.0, 12.0, "a", "a", 0.0, 0.0, True)
        D = lambda k, ms: tunnelrec._decide([A], ["a"], [np.array(k)], ms, False)[2]
        self.assertEqual(D([2, 2, 2, 2, 2], [out0, out1]), [])
        self.assertEqual(D([2, 1, 1, 2, 2], [out0, out1]), [], "a lid going on as a tube is no gap")
        self.assertEqual(D([0, 0, 0, 0, 0], []), [], "a stub, daylight end to end")
        self.assertTrue(D([2, 2, 2, 0, 0], [out0, gap]), "covered to a gap mouth, then daylight")
        self.assertTrue(D([2, 2, 0, 2, 2], [out0, out1, gap]), "a gap between two covered runs")
        self.assertTrue(D([0, 0, 2, 2, 2], [out1, gap]))
        before = tunnelrec.STATS.get("cut_gap", 0)
        tunnelrec._decide([A], ["a"], [np.array([2, 2, 0, 2, 2])], [out0, out1, gap], True)
        self.assertEqual(tunnelrec.STATS.get("cut_gap", 0), before + 1)
        self.assertFalse(hasattr(tunnelrec, "_gap_reach"))
        import inspect
        self.assertIn("_alone(", inspect.getsource(tunnelrec._prep))

    # ---- the whole invariant, through the real tunnelrec.builds / solve (only the native record reads are synthetic)

    class World(Map):
        """A map of tunnel parts with the record's reads for each (kinds per vertex, an outer portal at every covered
        end): the real tunnelrec._prep / _decide / solve run on it, whatever pool the resolver hands them."""

        def __init__(self, parts, kinds):
            LoneBore.Map.__init__(self, parts)
            self.kinds = kinds                          # {feature: kinds per vertex}
            self.raw = None
            self._ground = lambda xy: np.full(len(xy), 30.0)
            self._ends_ground = lambda q: np.zeros(len(q))
            self._observed_heights = lambda k, pool, xy: None
            self._road_caps = lambda xy, floor, th, ups, m, w, ground: (None, ups)
            self.cell_fn = None

        def mouths(self):
            out = []
            for (f, _j), (_sp, ln) in sorted(self.parts.items(), key=str):
                k = self.kinds[f]
                for at, nb in ((0, 1), (-1, -2)):
                    if len(ln) >= 2 and k[at] not in (0,):
                        d = ln[at] - ln[nb]
                        out.append((float(ln[at][0]), float(ln[at][1]), float(d[0]), float(d[1]), 20.0, f, f,
                                    float(ln[at][0]), float(ln[at][1]), False))
            return out

        def patches(self):
            from types import SimpleNamespace
            from unittest import mock
            import fast
            import roadsys
            fr = SimpleNamespace(geodetic_to_enu=self.frame.geodetic_to_enu)
            return [mock.patch.object(roadsys, "region", lambda la, lo: (1, fr)),
                    mock.patch.object(roadsys, "_squares_for", lambda *a, **k: [self]),
                    mock.patch.object(fast._ef, "roadsys_blend", lambda sqs, d, tg, fe, b: np.zeros(len(d))),
                    mock.patch.object(fast._ef, "roadsys_tunnel_kinds",
                                      lambda sqs, d, tg, fe: (np.array(self.kinds[fe[0]]), np.full(len(d), 20.0))),
                    mock.patch.object(fast._ef, "roadsys_tunnel_mouths", lambda sqs: self.mouths())]

    @staticmethod
    def reach(wa, wb):
        import roadmesh
        return (wa + wb) / 2 + 2 * roadmesh.TUNNEL_SHOULDER + 1.0

    @staticmethod
    def dense(ln, step):
        s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(ln, axis=0).T))]
        t = np.unique(np.r_[np.arange(0.0, s[-1], step), s[-1]])
        return np.column_stack((np.interp(t, s, ln[:, 0]), np.interp(t, s, ln[:, 1]))), t

    @classmethod
    def brute_dist(cls, a, b):
        """The least distance of two polylines, by brute force (0.25 m samples of each against the other's segments;
        a crossing lies within 0.125 m of a sample)."""
        def to_segs(p, ln):
            if len(ln) < 2:
                return float(np.hypot(*(p - ln[0]).T).min())
            best = np.inf
            for u, v in zip(ln[:-1], ln[1:]):
                d = v - u
                L2 = float(d @ d)
                t = np.clip(((p - u) @ d) / L2, 0.0, 1.0) if L2 > 0 else np.zeros(len(p))
                best = min(best, float(np.hypot(*(u + t[:, None] * d - p).T).min()))
            return best
        pa = cls.dense(a, 0.25)[0] if len(a) >= 2 else a
        pb = cls.dense(b, 0.25)[0] if len(b) >= 2 else b
        return min(to_segs(pa, b), to_segs(pb, a))

    @classmethod
    def brute_fold(cls, a, r, slack):
        """Does the line come back onto itself: two of its points (1 m samples, pairwise) nearer than
        min(r, half the arc between them) - slack?"""
        p, t = cls.dense(a, 1.0)
        for i in range(0, len(p), 512):
            d = np.hypot(p[i:i + 512, None, 0] - p[None, :, 0], p[i:i + 512, None, 1] - p[None, :, 1])
            arc = np.abs(t[i:i + 512, None] - t[None, :])
            if (d < np.minimum(r, 0.5 * arc) - slack).any():
                return True
        return False

    def world(self, rng, scen):
        """(parts {key: (spec, line)}, kinds {feature: per vertex}, lone: the keys the scenario leaves a lone bore)."""
        w = float(rng.choice([4.0, 7.0, 14.0]))
        sp = Spec(w, "primary")
        r = self.reach(w, 14.0)

        def walk(p, h, n, lo=40.0, hi=300.0, turn=0.25):
            pts = [np.asarray(p, np.float64)]
            for _ in range(n):
                h += float(rng.uniform(-turn, turn))
                pts.append(pts[-1] + float(rng.uniform(lo, hi)) * np.array([np.cos(h), np.sin(h)]))
            return np.array(pts), h
        h0 = float(rng.uniform(0, 6.28))
        a, ha = walk(rng.uniform(-3000, 3000, 2), h0, int(rng.integers(2, 5)))
        t1 = np.array([np.cos(ha), np.sin(ha)])
        cov = lambda n: np.full(n, 2, np.int64)
        parts, kinds, lone = {}, {}, set()
        ka = cov(len(a))
        wx = float(rng.choice([4.0, 7.0, 14.0]))
        spx = Spec(wx, "primary")
        x = None
        if scen == "lone":
            lone.add(("a", 0))
            pick = int(rng.integers(4))
            if pick == 1:                               # (a lid going on as a tube, a 255 past the run's end)
                ka = np.array([1] * (len(a) - 1) + [2], np.int64) if rng.random() < 0.5 else np.r_[cov(len(a) - 1), 255]
            elif pick == 2:                             # (a stub: daylight end to end)
                ka = np.zeros(len(a), np.int64)
            elif pick == 3:                             # (another bore far off, a lone bore too)
                n0 = np.array([-np.sin(h0), np.cos(h0)])
                side = float(rng.choice([-1.0, 1.0]))
                x, _ = walk(a[0] + side * n0 * float(rng.choice([45.0, 60.0, 900.0, 5000.0])) - 400.0 * np.array([np.cos(h0), np.sin(h0)]),
                            h0 + 3.14159, 1, 40.0, 200.0, 0.0)
                lone.add(("x", 0))
        elif scen == "twin":
            n0 = np.array([-np.sin(h0), np.cos(h0)])
            x = a[:2] + n0 * float(rng.choice([0.8, 3.0, 6.0, 9.5, self.reach(w, wx) - 0.7]))
        elif scen == "junction":
            at = a[int(rng.integers(1, len(a) - 1))] if rng.random() < 0.5 else a[0] + (a[1] - a[0]) * float(rng.uniform(0.2, 0.8))
            x, _ = walk(at, h0 + float(rng.choice([-1.0, 1.0])) * float(rng.uniform(1.0, 2.0)), int(rng.integers(1, 3)))
        elif scen == "cross":
            mid = a[0] + (a[1] - a[0]) * float(rng.uniform(0.3, 0.7))
            u = np.array([np.cos(h0 + 1.2), np.sin(h0 + 1.2)])
            x = np.array([mid - 500.0 * u, mid + 500.0 * u])
        elif scen in ("split", "capseam"):
            if scen == "capseam":                       # (cells away from the start: the resolver's cap keeps one part)
                a = np.array([a[0], a[0] + float(rng.uniform(6000.0, 9000.0)) * t1])
                ka = cov(2)
            off = [np.zeros(2), 0.4 * np.array([-t1[1], t1[0]]), 0.8 * t1, 1.9 * t1][int(rng.integers(4))]
            x, _ = walk(a[-1] + off, ha, int(rng.integers(1, 3)))
        elif scen == "fold":
            L = float(rng.uniform(60.0, 200.0))
            d = float(rng.choice([0.3, 2.0, 5.0]))
            back = float(rng.uniform(40.0, L - 10.0))
            t0, n0 = np.array([np.cos(h0), np.sin(h0)]), np.array([-np.sin(h0), np.cos(h0)])
            a = np.array([a[0], a[0] + L * t0, a[0] + L * t0 + d * n0, a[0] + (L - back) * t0 + d * n0])
            ka = cov(4)
        elif scen == "gap":
            xs = np.r_[0.0, np.cumsum(rng.uniform(20.0, 80.0, 5))]
            a = a[0] + xs[:, None] * np.array([np.cos(h0), np.sin(h0)])
            ka = np.array([[2, 2, 2, 0, 0, 0], [0, 0, 0, 2, 2, 2], [2, 2, 0, 0, 2, 2], [1, 1, 0, 0, 2, 2], [2, 0, 0, 0, 0, 2],
                           [2, 2, 2, 2, 0, 0]][int(rng.integers(6))], np.int64)
        if rng.random() < 0.5:
            a, ka = a[::-1].copy(), ka[::-1].copy()
        if ka[0] == 255:                                # (255 only past the run's end: _fill's own cases are FillAndGaps')
            a, ka = a[::-1].copy(), ka[::-1].copy()
        parts[("a", 0)], kinds["a"] = (sp, a), ka
        if x is not None:
            if rng.random() < 0.5:
                x = x[::-1].copy()
            parts[("x", 0)], kinds["x"] = (spx, x), cov(len(x))
        return parts, kinds, lone

    def test_the_record_builds_only_a_lone_bore_whoever_asks_first(self):
        """The whole invariant over twin / junction / crossing / split / fold / gap / cap-seam maps and lone bores,
        through the real builds() and solve(): (1) what the record builds is, by brute force, a lone bore: no other
        tunnel part of the map within twin reach of its line, not coming back onto itself, no daylight vertex beside a
        covered one; (2) the answer and the solved floor of a part are the map's, the same bytes whichever pool the
        resolver handed over (the part alone as under the 24-cell cap, or every part) and whichever part was asked
        first; (3) a network of two parts is never built; (4) the lone bores ARE built (no vacuous pass)."""
        from contextlib import ExitStack
        scens = ["lone", "lone", "lone", "twin", "junction", "cross", "split", "capseam", "fold", "gap"]
        rng = np.random.default_rng(259131)
        built_lone, seen, bad = 0, {s: 0 for s in scens}, []
        for trial in range(240):
            scen = scens[trial % len(scens)]
            parts, kinds, lone = self.world(rng, scen)
            keys = sorted(parts, key=str)

            def ask(order, pool_of):
                st = self.World(parts, kinds)
                out = {}
                with ExitStack() as es:
                    for p in st.patches():
                        es.enter_context(p)
                    for k in order:
                        pool = {q: parts[q] for q in pool_of(k)}
                        b = tunnelrec.builds(st, [k], pool)
                        sol = tunnelrec.solve(st, [k], pool)
                        self.assertEqual(b, sol is not None, "builds() and solve() differ")
                        out[k] = None if sol is None else (np.asarray(sol[k][0], np.float64).tobytes(), repr(sol[k][1:]))
                        if len(keys) > 1:
                            self.assertFalse(tunnelrec.builds(st, keys, {q: parts[q] for q in keys}), "a network of two parts")
                return out
            runs = [ask(keys, lambda k: [k]), ask(keys[::-1], lambda k: [k]), ask(keys, lambda k: keys),
                    ask(keys[::-1], lambda k: keys)]
            for k in keys:
                note = (trial, scen, k, {str(q): (v[0].width, v[1].tolist(), kinds[q[0]].tolist()) for q, v in parts.items()})
                got = [r[k] for r in runs]
                if any(g != got[0] for g in got):
                    bad.append(("the pool handed over or the ask order changes a part's answer or floor", note))
                    continue
                if got[0] is None:
                    if k in lone and all(self.brute_dist(parts[k][1], parts[q][1]) >
                                         self.reach(parts[k][0].width, parts[q][0].width) + tunnelrec.__dict__.get("ALONE_MARGIN_M", 1.0) + 0.6
                                         for q in keys if q != k):
                        bad.append(("a lone bore left on the legacy solve", note))
                    continue
                # built: by brute force a lone, gap-free, non-folding bore
                sp, ln = parts[k]
                kk = kinds[k[0]]
                kk = kk[kk != 255]
                if (kk == 0).any() and (kk != 0).any():
                    bad.append(("built with a daylight gap inside", note))
                for q in keys:
                    if q != k and self.brute_dist(ln, parts[q][1]) < self.reach(sp.width, parts[q][0].width) + 0.4:
                        bad.append(("built with another tunnel part within twin reach", note))
                if self.brute_fold(ln, self.reach(sp.width, sp.width), 2.0):
                    bad.append(("built although it comes back onto itself", note))
                if k not in lone:
                    bad.append(("built in a scenario that is no lone bore", note))
                built_lone += k in lone
                seen[scen] += 1
        self.assertEqual(len(bad), 0, f"{len(bad)} cases; first: {bad[:2]}")
        self.assertGreater(built_lone, 60, "the record builds the lone bores")
        self.assertEqual({s: n for s, n in seen.items() if s != "lone" and n}, {})

    def test_the_switch_is_in_no_player_setting(self):
        """BNE_ROADSYS_TUNNELS is EXPERIMENTAL: on only by the environment, never by a player setting."""
        import experimental
        import inspect
        src = inspect.getsource(experimental)
        code = "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())
        self.assertNotIn("BNE_ROADSYS_TUNNELS", code)

    def test_the_switch_is_set_nowhere_in_the_repo(self):
        """(own pass) ... and by no launcher, mod, build, packaging, hosting or CI file: outside the server's code, the
        native sources (comments) and the docs the name is only in two corpus files' notes; in the server no line
        both names it and sets an environment or a value to on."""
        import os
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if not os.path.isdir(os.path.join(root, "mod")):
            self.skipTest("not a checkout")
        skip = {".git", "native", "docs", "server", "target", "node_modules", "__pycache__", "cache", ".claude"}
        notes = {os.path.join("tools", "gallerycorpus.json"), os.path.join("tools", "tunnelcorpus.json")}
        found = []
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if not (d == root and x in skip) and x not in (".git", "__pycache__", "target"))
            for f in sorted(files):
                p = os.path.join(d, f)
                rel = os.path.relpath(p, root)
                try:
                    if rel in notes or os.path.islink(p) or os.path.getsize(p) > (4 << 20):
                        continue
                    with open(p, "rb") as fh:
                        if b"ROADSYS_TUNNELS" in fh.read():
                            found.append(rel)
                except OSError:
                    continue
        self.assertEqual(found, [], "the experimental switch named outside the server")
        sets = []
        sdir = os.path.join(root, "server")
        for f in sorted(os.listdir(sdir)):
            if f.endswith(".py"):
                with open(os.path.join(sdir, f), encoding="utf-8") as fh:
                    for n, ln in enumerate(fh, 1):
                        code = ln.split("#", 1)[0]
                        if "ROADSYS_TUNNELS" in code and any(w in code for w in ("environ", "putenv", "setdefault", '"on"', "'on'")):
                            sets.append((f, n))
        self.assertEqual(sets, [], "the experimental switch set by the server's own code")

    def test_a_cell_read_short_is_never_alone(self):
        """(own pass) _alone's cells read short (a fault in the read's scope): not alone, and the caller's build is
        marked too (a short map is never "nothing there"); read whole: alone."""
        import revisit
        a = np.array([[0.0, 0.0], [50.0, 0.0], [100.0, 0.0]])
        A = ("a", 0)
        st = self.Map({A: (self.SP, a)})
        with revisit.scope() as b:
            self.assertTrue(tunnelrec._alone(st, A, {A: (self.SP, a)}))
        self.assertTrue(b.complete)
        whole = st._cell_entries

        def short(ck):
            revisit.fault(here=True)
            return whole(ck)
        st._cell_entries = short
        with revisit.scope() as b:
            self.assertFalse(tunnelrec._alone(st, A, {A: (self.SP, a)}))
        self.assertFalse(b.complete)


class FreeEnds(unittest.TestCase):
    """(695, tq259, Codex r259-roadfix #1) A covered part end that owns no record portal and meets no other end of the
    network (no verified continuation) sends the network to the legacy solve, builds() and solve() alike (_prep: one
    _decide); never a covered section published with no frame, hole or hand-over."""

    A = np.array([[0.0, 0.0], [50.0, 0.0], [100.0, 0.0]])
    B = np.array([[100.3, 0.0], [150.0, 0.0]])          # (A's joint: the same map vertex, 0.3 m apart by the cells' copies)

    @staticmethod
    def m(ox, reach=20.0, f="a"):
        return (ox, 0.0, 1.0, 0.0, reach, f, f, ox, 0.0, False)

    def test_cases(self):
        D = tunnelrec._decide
        cov = lambda n: np.full(n, 2)
        # a lone covered part owning both its portals: built; one owning none at an end: free there
        self.assertEqual(D([self.A], ["a"], [cov(3)], [self.m(0.0), self.m(100.0)])[2], [])
        self.assertEqual(D([self.A], ["a"], [cov(3)], [self.m(0.0)])[2], [(0, 1)])
        # Codex's fixture: the portal's owner point 2.98 m off the part's end (two metrics' cuts): free, not a joint
        self.assertEqual(D([self.A], ["a"], [cov(3)], [self.m(0.0), self.m(100.0 - 2.98)])[2], [(0, 1)])
        # (round 12, the cut) another part in the network: every end free, met within OWN_M or not, owned or not
        every = [(0, 0), (0, 1), (1, 0), (1, 1)]
        self.assertEqual(D([self.A, self.B], ["a", "a"], [cov(3), cov(2)], [self.m(0.0), self.m(150.0)])[2], every)
        far = self.B + [tunnelrec.OWN_M + 0.01, 0.0]
        self.assertEqual(D([self.A, far], ["a", "a"], [cov(3), cov(2)], [self.m(0.0), self.m(far[-1][0])])[2], every)
        # a part daylight from end to end (a stub) needs no portal; (round 13) daylight beside cover in one part is
        # a portal inside the part: the legacy solve, whole
        self.assertEqual(D([self.A], ["a"], [np.zeros(3, np.int64)], [])[2], [])
        self.assertEqual(D([self.A], ["a"], [np.array([2, 2, 0])], [self.m(0.0)])[2], [(0, 0), (0, 1)])
        # a 255 end (a hair past the run) takes its neighbour's kind: covered, free
        self.assertEqual(D([self.A], ["a"], [np.array([2, 2, 255])], [self.m(0.0)])[2], [(0, 1)])
        # an owned end of a daylight part: no section carries its portal; a sliver (covered vertex, daylight
        # neighbour) is a gap
        end = self.m(100.0, 9.0)
        self.assertEqual(D([self.A], ["a"], [np.zeros(3, np.int64)], [end])[2], [(0, 1)])
        self.assertEqual(D([self.A], ["a"], [np.array([2, 2, 0])], [self.m(0.0), end])[2], [(0, 0), (0, 1)])
        self.assertEqual(D([self.A], ["a"], [np.array([2, 0, 2])], [self.m(0.0), end])[2], [(0, 0), (0, 1)])
        # a loop: the part's own other end meets it (a joint with itself): the legacy solve
        loop = np.array([[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [0.0, 0.0]])
        self.assertEqual(D([loop], ["a"], [cov(4)], [])[2], [(0, 0), (0, 1)])
        # the counts: one rule per network sent back
        before = dict(tunnelrec.STATS)
        D([self.A, self.B], ["a", "a"], [cov(3), cov(2)], [])
        D([loop], ["a"], [cov(4)], [])
        D([self.A], ["a"], [cov(3)], [self.m(0.0)])
        D([self.A], ["a"], [np.array([2, 0, 2])], [self.m(0.0), end])
        D([self.A], ["a"], [np.zeros(3, np.int64)], [end])
        self.assertEqual([tunnelrec.STATS[k] - before.get(k, 0)
                          for k in ("cut_joint", "cut_loop", "unowned_free", "bad_owned", "cut_gap", "cut_alone")], [1, 1, 1, 1, 1, 0])

    def test_prep_refuses_a_network_of_two_parts_before_reading_anything(self):
        """(round 12, own pass) _prep's own part count is _decide's first rule on the network as the pool has it: two
        parts, or one part and one the pool gives under two points (comp counts, not the usable keys), are refused
        before the covered-way test, a square or a kind is read (a store that raises on any read), for builds() and
        solve() alike; counted cut_joint once per counted call."""
        from unittest import mock
        import fast

        class Store:
            def __getattr__(self, name):
                raise AssertionError("read " + name)
        pool = {"a": (Spec(7.0, "primary"), self.A), "b": (Spec(7.0, "primary"), self.B),
                "c": (Spec(7.0, "primary"), self.A[:1])}
        with mock.patch.object(fast, "require", lambda *a, **k: None):
            for comp in (["a", "b"], ["a", "c"], ["a", "b", "c"]):
                before = tunnelrec.STATS["cut_joint"]
                self.assertFalse(tunnelrec.builds(Store(), comp, pool))
                self.assertEqual(tunnelrec.STATS["cut_joint"], before)
                self.assertIsNone(tunnelrec.solve(Store(), comp, pool))
                self.assertEqual(tunnelrec.STATS["cut_joint"], before + 1)
            with self.assertRaises(AssertionError):         # (one part: the reads begin)
                tunnelrec.builds(Store(), ["a"], pool)

    def test_builds_and_solve_read_one_decision(self):
        from unittest import mock
        calls = []

        def prep(store, comp, pool, count=True):
            calls.append(count)
            return None
        with mock.patch.object(tunnelrec, "_prep", prep):
            self.assertFalse(tunnelrec.builds(None, set(), {}))
            self.assertIsNone(tunnelrec.solve(None, set(), {}))
        self.assertEqual(calls, [False, True])


class LegacyPins(unittest.TestCase):
    def test_round_a_tunnel_the_record_does_not_build_the_targets_are_the_old_ones(self):
        # (636) a line with the record's dig at a mouth (low 1) and its legacy variant (the tunnel fade, no mouth low):
        # pins_near takes the legacy one only when legacy() says the tunnel is left off the record (under water);
        # (637, T1 r5) each tunnel on the line's stroke on its own: another tunnel's mouth (one the record builds) keeps
        # its dig when this one is left off (I-395 N, round 4: the line's nearest tunnel decided for all)
        import roadsys
        old = roadsys._square_pins
        self.addCleanup(setattr, roadsys, "_square_pins", old)
        la = np.linspace(40.0, 40.0005, 6)
        lo = np.full(6, -74.0)
        inf = np.full(6, np.inf)
        # (695, tq259) one question per tunnel RANGE, held for both ends: "tun" 0, "rec" 1 (blob: the questions only)
        qll = (("tun", 40.0, -74.0), ("rec", 40.0005, -74.0))
        import struct
        blob = b"RSKC" + struct.pack("<Q", len(qll)) + b"".join(struct.pack("<Q", len(f)) + f.encode() + struct.pack("<dd", a, b)
                                                       for f, a, b in qll) + struct.pack("<Q", 0)

        def line(*tuns, hand_m=40.0):
            extra = roadsys._legacy_run((np.ones(6), inf, hand_m, qll, list(tuns), [], blob), np.arange(6))
            return (np.zeros((6, 2)), la, lo, np.full(6, 5.0), 4.0, np.ones(6), np.ones(6), np.zeros(6), np.ones(6)) + extra
        # "tun" nearest (1 m, its mouth on the line), "rec" farther (200 m along: past its fade, its mouth too)
        near = (1.0, 0, 0, 0, np.full(6, 1.0), np.zeros(6), inf, inf, inf)
        other = (200.0, 0, 1, 1, np.full(6, 200.0), np.full(6, 200.0), inf, inf, inf)
        lines = [line(near)]
        roadsys._square_pins = lambda fid, frame, sq, cell_fn, ground_ll: lines

        def today(a, b):
            return np.full(len(a), 7.0)            # (the plans 2 m over the profile: a dig)
        dug = roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today)
        self.assertTrue(dug)
        same = roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today, legacy=lambda f, a, b: False)
        self.assertEqual(repr(dug), repr(same))
        old_ = roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today, legacy=lambda f, a, b: f == "tun")
        self.assertEqual(old_, [], "no dig round a tunnel left off the record")
        lines[:] = [line(near, other)]
        both = roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today, legacy=lambda f, a, b: f == "rec")
        self.assertEqual(repr(both), repr(dug), "the record-built tunnel's mouth keeps its dig")
        self.assertEqual(roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today, legacy=lambda f, a, b: True), [])
        # the legacy tunnel nearer (125 m: past its fade) than the record's mouth (130 m, hand-over 200 m): round 4 took
        # the nearest's legacy for the whole line and lost the record mouth's dig; now only that tunnel's
        a = (125.0, 0, 0, 0, np.full(6, 125.0), np.full(6, 125.0), inf, inf, inf)
        b = (130.0, 0, 1, 1, np.full(6, 130.0), np.full(6, 130.0), inf, inf, inf)
        lines[:] = [line(a, b, hand_m=200.0)]
        part = roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today, legacy=lambda f, a, b: f == "tun")
        u = 1.0 - 130.0 / 200.0
        self.assertTrue(part)
        self.assertAlmostEqual(float(part[0][2][0]), round(-2.0 * round(u * u * (3.0 - 2.0 * u), 4), 4), places=4)
        far = (roadsys.LEGACY_REACH_M + 1.0, 0, 1, 1, np.full(6, 300.0), np.full(6, 300.0), np.full(6, 300.0), inf, inf)
        lines[:] = [line(far)]
        asked = []

        def ask(f, a, b):
            asked.append(f)
            return True
        roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today, legacy=ask)
        self.assertEqual(asked, [], "a tunnel past LEGACY_REACH_M (its mouths past the hand) is not asked about")


class FallbackLegacy(unittest.TestCase):
    def test_a_record_fallback_takes_the_old_solves_targets(self):
        # (T1 r4) a dry network the record cannot build (a square not at hand: the legacy solve) is one the grading
        # takes the old targets round (feature_legacy -> pins_near legacy), as a wet one; one the record builds is not;
        # an answer read short is this query's alone (never kept, the caller's scope faulted)
        import threading
        from types import SimpleNamespace
        import revisit
        import roads
        import roadsys
        fid, frame = roadsys.region(40.0, -74.0)
        e, n, _u = frame.geodetic_to_enu(np.array([40.0, 40.001]), np.array([-74.0, -74.0]), 0.0)
        pool0 = {("tun", 0): (None, np.column_stack((e, n)))}
        old_sq, old_b = roadsys._squares_for, tunnelrec.builds
        self.addCleanup(setattr, roadsys, "_squares_for", old_sq)
        self.addCleanup(setattr, tunnelrec, "builds", old_b)
        store = SimpleNamespace(frame=frame, cell_fn=None)
        roadsys._squares_for = lambda *a: [None]
        self.assertFalse(tunnelrec.builds(store, set(pool0), pool0))
        self.assertIsNone(tunnelrec.solve(store, set(pool0), pool0))
        short = [False]

        def builds(st, comp, pool):
            if short[0]:
                revisit.fault(here=True)
            return verdict[0]
        tunnelrec.builds = builds

        def stub(wet):
            return SimpleNamespace(lock=threading.Lock(), wet=(lambda la, lo: 0.0) if wet is not None else None, frame=frame,
                                   _load=lambda ck, pool, ground: pool.update(pool0),
                                   _resolve=lambda key, pool, ground, loaded: set(pool),
                                   _chain_wet=lambda comp, pool: bool(wet))
        for wet, builds_, want in ((None, False, True), (None, True, False), (True, True, True), (False, False, True)):
            verdict = [builds_]
            self.assertEqual(roads.TunnelProfiles.feature_legacy(stub(wet), "tun", 40.0, -74.0), want, (wet, builds_))
        st = stub(None)
        verdict, short[0] = [False], True
        with revisit.scope() as b:
            self.assertTrue(roads.TunnelProfiles.feature_legacy(st, "tun", 40.0, -74.0))
        self.assertFalse(b.complete)
        self.assertEqual(st._feat_legacy, {}, "a short answer is never kept")
        verdict, short[0] = [True], False
        self.assertFalse(roads.TunnelProfiles.feature_legacy(st, "tun", 40.0, -74.0))
        self.assertEqual(list(st._feat_legacy.values()), [False])
        self.assertFalse(roads.TunnelProfiles.feature_legacy(st, "other", 40.0, -74.0), "no part of that feature")
        # (T1 r5) a feature that is two tunnels: only the one at the point is asked about (I-395's motorway: a southern
        # cover in a fallback network, the northern mouth's network built by the record)
        e2, n2, _u = frame.geodetic_to_enu(np.array([40.01, 40.011]), np.array([-74.0, -74.0]), 0.0)
        pool2 = {("tun", 0): (None, np.column_stack((e, n))), ("tun", 16): (None, np.column_stack((e2, n2)))}
        st2 = SimpleNamespace(lock=threading.Lock(), wet=None, frame=frame, _load=lambda ck, pool, ground: pool.update(pool2),
                              _resolve=lambda key, pool, ground, loaded: {key}, _chain_wet=lambda comp, pool: False)
        tunnelrec.builds = lambda st, comp, pool: ("tun", 16) not in comp     # (the northern one falls back)
        self.assertFalse(roads.TunnelProfiles.feature_legacy(st2, "tun", 40.0005, -74.0))
        self.assertTrue(roads.TunnelProfiles.feature_legacy(st2, "tun", 40.0105, -74.0))


class CoveredWay(unittest.TestCase):
    def test_an_uncovered_service_network_stays_on_the_legacy_solve(self):
        # (T1 r4) service ways the ground never covers (a building passage, a car park's lower deck) are covered ways at
        # the street's level: no record (the legacy solve draws them on the street); under a hill, a joint inside it
        # or a road of another class, the record builds them
        from types import SimpleNamespace
        a = np.column_stack((np.linspace(0.0, 30.0, 7), np.zeros(7)))
        b = np.column_stack((np.full(5, 30.0), np.linspace(0.0, 15.0, 5)))
        pool = {("p", 0): (Spec(3.5, "service"), a), ("p", 1): (Spec(3.5, "service"), b)}

        def ground(fn):
            return SimpleNamespace(raw=None, _ground=lambda xy: fn(np.asarray(xy, np.float64)))
        flat = ground(lambda xy: np.full(len(xy), 10.0))
        hill = ground(lambda xy: 10.0 + 12.0 * np.exp(-((xy[:, 0] - 15.0) / 6.0) ** 2))
        knob = ground(lambda xy: 10.0 + 12.0 * np.exp(-(np.hypot(xy[:, 0] - 30.0, xy[:, 1]) / 5.0) ** 2))
        keys = sorted(pool, key=str)
        self.assertTrue(tunnelrec._covered_way(flat, keys, pool))
        self.assertFalse(tunnelrec.builds(flat, set(pool), pool))
        self.assertIsNone(tunnelrec.solve(flat, set(pool), pool))
        self.assertFalse(tunnelrec._covered_way(hill, keys, pool), "under a hill: a tunnel")
        self.assertFalse(tunnelrec._covered_way(knob, keys, pool), "a joint inside a hill")
        main = dict(pool)
        main[("p", 1)] = (Spec(7.0, "primary"), b)
        self.assertFalse(tunnelrec._covered_way(flat, keys, main), "another class: the record's")


if __name__ == "__main__":
    unittest.main()
