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

    def test_gap_reach_reads_only_gap_mouths_of_the_feature(self):
        G = tunnelrec._gap_reach
        q = np.array([50.0, 0.0])
        self.assertIsNone(G([self.m(50.0, 0.0, 9.0, "a")], "a", q), "a range end's portal is no gap mouth")
        self.assertIsNone(G([self.m(50.0, 0.0, 9.0, "b", inner=True)], "a", q))
        self.assertIsNone(G([self.m(50.0 + tunnelrec.MOUTH_NEAR_M + 0.01, 0.0, 9.0, "a", inner=True)], "a", q))
        # (an inner mouth is matched on its own feature, not the owner's: the range's end may be another way)
        self.assertEqual(G([self.m(53.0, 0.0, 9.0, "a", of="z", inner=True), self.m(51.0, 0.0, 4.0, "a", of="z", inner=True)],
                           "a", q), 4.0)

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
        # (695, tq259: _prep decides each end (_decide: _ends, _seams, _free_ends) for builds() and solve() alike)
        self.assertIn("_decide(", inspect.getsource(tunnelrec._prep))
        self.assertIn("_ends(", inspect.getsource(tunnelrec._decide))
        self.assertFalse(hasattr(tunnelrec, "_seams"))
        self.assertNotIn("roadsys_tunnel_mouths", src)
        for gone in ("JOIN_M", "_joints", "STUB_M", "PORTAL_FACE_COS"):
            self.assertNotIn(gone, src)
        self.assertFalse(hasattr(tunnelrec, "_joints"))


class SeamMouths(unittest.TestCase):
    """(695, tq259, Codex r259-roadfix #2, r259c #1) A record gap mouth at a part's end (a feature seam the pool cut at
    the mouth's station): the covered side's end is the joint's gap portal with the mouth's hole; the gap side's end
    reads daylight (no covered sliver, no portal). Codex's fixture: covered part A ends at the inner mouth at station 95, B runs 95 99 100
    104 into the gap; the record's mouth (12 m reach) is named for A's feature."""

    A = np.array([[0.0, 0.0], [50.0, 0.0], [95.0, 0.0]])
    B = np.array([[95.0, 0.0], [99.0, 0.0], [100.0, 0.0], [104.0, 0.0]])
    GAP = (95.0, 0.0, 1.0, 0.0, 12.0, "a", "a", 0.0, 0.0, True)       # (inner: owner point the range's far end)
    OUT = (0.0, 0.0, -1.0, 0.0, 20.0, "a", "a", 0.0, 0.0, False)

    def test_the_covered_end_is_the_joints_gap_portal(self):
        """(r259c-roadfix #1: _seams gave the covered end the mouth's reach AND a lift target while its vertex could
        read daylight; now the joint's vertex kinds decide the frame, the hole and the missing hand-over together)"""
        D = tunnelrec._decide
        kin = [np.array([2, 2, 2]), np.array([2, 0, 0, 0])]           # (B: SqStroke::run_at's 99 is the gap's)
        own, fill, free, jm, groups = D([self.A, self.B], ["a", "b"], kin, [self.OUT, self.GAP])
        self.assertEqual((own, free, jm), ([(20.0, None), (None, None)], [], [(False, True), (False, False)]))
        self.assertEqual(groups, [[(0, 0)], [(0, 1), (1, 0)], [(1, 1)]])
        self.assertEqual([k.tolist() for k in fill], [[2, 2, 2], [0, 0, 0, 0]], "B's sliver at the joint reads daylight")
        self.assertEqual(kin[1].tolist(), [2, 0, 0, 0], "inputs untouched")
        # either way round; no mouth is matched to the end (the record's kinds decide): the same without the mouth
        rA, rB = self.A[::-1].copy(), self.B[::-1].copy()
        for ms in ([self.OUT, self.GAP], [self.OUT]):
            own, fill, free, jm, _g = D([rB, rA], ["b", "a"], [np.array([0, 0, 0, 2]), np.array([2, 2, 2])], ms)
            self.assertEqual((own, free, jm), ([(None, None), (None, 20.0)], [], [(False, False), (True, False)]))
            self.assertEqual(fill[0].tolist(), [0, 0, 0, 0])
        # Codex r259c #1: the mouth at 95, the seam at 95.5: A's end vertex is daylight, so is the joint: no joint
        # portal, no owned reach on A's end (the frame is A's last covered vertex, a gap portal inside the part)
        A2, B2 = np.array([[0.0, 0.0], [91.5, 0.0], [95.5, 0.0]]), np.array([[95.5, 0.0], [99.5, 0.0]])
        own, fill, free, jm, _g = D([A2, B2], ["a", "b"], [np.array([2, 2, 0]), np.array([0, 0])], [self.OUT, self.GAP])
        self.assertEqual((own, free, jm), ([(20.0, None), (None, None)], [], [(False, False), (False, False)]))
        # a sliver on its own at a joint (the run ends inside the other part's last segment) reads daylight
        own, fill, free, jm, _g = D([A2, B2], ["a", "b"], [np.array([2, 2, 0]), np.array([2, 0])], [self.OUT, self.GAP])
        self.assertEqual((free, jm, fill[1].tolist()), ([], [(False, False), (False, False)], [0, 0]))
        # the legacy solve: two covered ends next to a daylight one; a gap shorter than a segment at a joint (a
        # daylight end going on covered, next to a covered end); an owned portal whose end reads daylight or a sliver
        A3 = np.array([[50.0, 40.0], [90.0, 3.0], [95.0, 0.0]])
        self.assertEqual(D([self.A, A3, self.B], ["a", "c", "b"], [np.full(3, 2), np.full(3, 2), np.zeros(4, int)], [self.OUT])[2],
                         [(1, 0), (0, 1), (1, 1)])            # (A3's free start, then the joint's two)
        self.assertEqual(D([self.A, self.B], ["a", "b"], [np.full(3, 2), np.array([0, 2, 2, 0])], [self.OUT])[2], [(0, 1)])
        end = (95.0, 0.0, 1.0, 0.0, 9.0, "a", "a", 95.0, 0.0, False)
        self.assertEqual(D([self.A], ["a"], [np.array([2, 2, 0])], [self.OUT, end])[2], [(0, 1)])
        self.assertEqual(D([self.A], ["a"], [np.array([2, 0, 2])], [self.OUT, end])[2], [(0, 0), (0, 1)])
        # all covered, all daylight: plain joints
        for kk in (2, 0):
            own, fill, free, jm, _g = D([self.A, self.B], ["a", "b"], [np.full(3, kk), np.full(4, kk)], [])
            self.assertEqual((free, jm), ([(0, 0), (1, 1)] if kk else [], [(False, False), (False, False)]))

    def test_fill_and_the_slivers_before_the_joints(self):
        """(own pass after r259c, both found by JointNetworks) _fill: a leading 255 is its run's (2 before a lid was a
        zero-length tube section holding the start's portal), a first vertex of another covered kind than the second
        takes the second's. _joint_mouths: every joint's slivers read daylight before any joint is decided (a
        2-vertex part between two joints: one list order was the legacy solve, the other built)."""
        F = lambda *k: tunnelrec._fill([np.array(k)])[0].tolist()
        self.assertEqual(F(255, 1, 1, 255), [1, 1, 1, 1])
        self.assertEqual(F(255, 255, 0, 2, 255), [0, 0, 0, 2, 2])
        self.assertEqual(F(255, 255), [2, 2])
        self.assertEqual(F(1, 2, 2), [2, 2, 2])
        self.assertEqual(F(2, 1, 0), [1, 1, 0])
        self.assertEqual(F(2, 0, 1), [2, 0, 1], "a sliver is _joint_mouths' to decide")
        self.assertEqual(F(0, 2, 1), [0, 2, 1])
        self.assertEqual([s for s in tunnelrec._runs(F(255, 1, 1, 0)) if s[2] and s[0] == s[1]], [])
        # A covered 0..60, P 60..65 reads (0, 2): its end a sliver at the joint with C, C covered from 65
        A = np.array([[0.0, 0.0], [30.0, 0.0], [60.0, 0.0]])
        P = np.array([[60.0, 0.0], [65.0, 0.0]])
        C = np.array([[65.0, 0.0], [100.0, 0.0], [150.0, 0.0]])
        ms = [(0.0, 0.0, -1.0, 0.0, 20.0, "a", "a", 0.0, 0.0, False), (150.0, 0.0, 1.0, 0.0, 20.0, "c", "c", 150.0, 0.0, False)]
        parts = [(A, "a", np.full(3, 2)), (P, "p", np.array([0, 2])), (C, "c", np.full(3, 2))]
        for order in ([0, 1, 2], [2, 1, 0], [1, 0, 2], [1, 2, 0]):
            ps = [parts[o] for o in order]
            _own, fill, free, jm, _g = tunnelrec._decide([p[0] for p in ps], [p[1] for p in ps], [p[2] for p in ps], ms, False)
            self.assertEqual(free, [], order)
            self.assertEqual({order[i]: j for i, j in enumerate(jm)}, {0: (False, True), 1: (False, False), 2: (True, False)})
            self.assertEqual(fill[order.index(1)].tolist(), [0, 0])

    def test_groups_are_the_components_within_own_m(self):
        G = tunnelrec._groups
        P = lambda x0, x1: np.array([[x0, 0.0], [x1, 0.0]])
        self.assertEqual(G([P(0, 50), P(50.3, 90)]), [[(0, 0)], [(0, 1), (1, 0)], [(1, 1)]])
        self.assertEqual(G([P(0, 50), P(50 + tunnelrec.OWN_M, 90)]), [[(0, 0)], [(0, 1)], [(1, 0)], [(1, 1)]])
        # transitive (0.9 + 0.9 m), whatever the order; a loop's two ends are one group
        want = [{(0, 1), (1, 0), (2, 0)}]
        for order in ([0, 1, 2], [2, 1, 0], [1, 2, 0]):
            ls = [P(0, 50), P(50.9, 90), P(51.8, 120)]
            got = G([ls[o] for o in order])
            self.assertEqual([{(order[i], e) for i, e in g} for g in got if len(g) > 1], want)
        loop = np.array([[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [0.0, 0.0]])
        self.assertEqual(G([loop]), [[(0, 0), (0, 1)]])

    def test_joint_floors(self):
        """(r259c-roadfix #2) Codex's probe: coincident covered ends on the record's 0 m, only A measured at -3 m:
        both 0 at the joint (was -3 / 0); both measured: the lower, on both; a portal end keeps the hull's."""
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        J = tunnelrec._joint_floors
        n = 26
        arcs = [np.arange(n) * 4.0] * 2
        secs = [[(0, n - 1, 2)]] * 2
        recs = [np.zeros(n), np.zeros(n)]
        groups = [[(0, 0)], [(0, 1), (1, 0)], [(1, 1)]]
        jends = [(False, True), (True, False)]
        a, b = J(groups, jends, recs, [np.full(n, -3.0), None], arcs, secs)
        self.assertEqual((a[-1], b[0], a[0]), (0.0, 0.0, 0.0))
        self.assertLess(float(a.min()), -2.9, "measured inside (eased onto the portal and the joint)")
        self.assertEqual(b.tolist(), [0.0] * n)
        a, b = J(groups, jends, recs, [np.full(n, -3.0), np.full(n, -5.0)], arcs, secs)
        self.assertEqual((a[-1], b[0], a[0], b[-1]), (-5.0, -5.0, 0.0, 0.0))
        self.assertTrue((np.diff(a[n // 2:]) <= 1e-12).all(), "A eases down onto the joint")
        # one end there a portal (a joint's gap portal): the record's height, whatever is measured
        a, b = J(groups, [(False, False), (True, False)], recs, [np.full(n, -3.0), np.full(n, -5.0)], arcs, secs)
        self.assertEqual((a[-1], b[0]), (0.0, 0.0))
        # unequal record heights: the lower, on both ends
        a, b = J(groups, jends, [np.zeros(n), np.full(n, -0.05)], [None, None], arcs, secs)
        self.assertEqual((a[-1], b[0], a[-2]), (-0.05, -0.05, 0.0))
        self.assertEqual(recs[0].tolist(), [0.0] * n, "inputs untouched")

    def test_solve_gives_the_portal_to_the_covered_part(self):
        """solve end to end on the fixture (Codex's source probe): A keeps its 12 m hole and portal at 95, B is all
        daylight (no frame at 99, no 4 m fallback hole on the gap's side)."""
        from types import SimpleNamespace
        from unittest import mock
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        keys = [("a", 0), ("b", 0)]
        lines = [self.A, self.B]
        per = [("a", None, np.zeros(3), np.array([2, 2, 2]), np.full(3, 20.0)),
               ("b", None, np.zeros(4), np.array([2, 0, 0, 0]), np.full(4, 0.0))]
        lls = [(np.zeros(3), np.zeros(3)), (np.zeros(4), np.zeros(4))]
        pool = {keys[0]: (Spec(7.0, "primary"), self.A), keys[1]: (Spec(7.0, "primary"), self.B)}
        frame = SimpleNamespace(geodetic_to_enu=lambda la, lo, z: (None, None, np.asarray(z, np.float64)))
        store = SimpleNamespace(frame=frame, raw=None, _ground=lambda xy: np.where(np.asarray(xy)[:, 0] < 95.5, 30.0, 0.5),
                                _ends_ground=lambda q: np.zeros(len(q)), _road_caps=None,
                                _observed_heights=lambda k, pool, xy: None)
        mouths = [self.OUT, self.GAP]
        own, fill, free, jm, groups = tunnelrec._decide(lines, ["a", "b"], [p[3] for p in per], mouths)
        self.assertEqual(free, [])
        with mock.patch.object(tunnelrec, "_prep", lambda *a, **k: (keys, lls, lines, [None], per, mouths, own, fill, jm, groups)):
            out = tunnelrec.solve(store, set(keys), pool)
        floor, secs, subs, holes, joints = out[keys[0]]
        self.assertEqual((secs, holes, joints), ([(0, 2, 2)], {0: (20.0, 12.0)}, (False, False)))
        self.assertEqual(subs[0][3], (True, True))
        floor, secs, subs, holes, joints = out[keys[1]]
        self.assertEqual((secs, holes), ([(0, 3, 0)], {}))
        self.assertEqual(subs, {0: (0, None, None, None, None)})


class JointInvariant(unittest.TestCase):
    """(695, tq259, Codex r259c-roadfix #1 / #2: the whole invariant, not the two fixtures) A straight tunnel from an
    outer portal at 0 to a record gap mouth at M, cut by the pool at a feature seam S near M (M - S from -24 to 24 m,
    0 and 0.5 m among them), the two parts' ends coincident or a hair apart, either list order, either direction,
    the mouth named for either feature, the vertex at M's station read covered or daylight; a measured floor on
    neither, one or both parts. Through roads.TunnelProfiles._solve (the record caller: what is committed). When the
    record builds the network:
      one position: the mouth has ONE frame, on a vertex within one pool segment (+ OWN_M) of M, with one hole there,
          and no lift target anywhere but the outer portal (the hand-over is where the frame is, or nowhere);
      no covered section of zero length, no covered part end without a frame or a covered continuation;
      one floor: part ends within OWN_M commit one height, the record's unless every end there is measured."""

    def run_case(self, rng, off, gap, order, rev, mf, at_m, meas, ends_z):
        from types import SimpleNamespace
        from unittest import mock
        import threading
        import fast
        import roads
        import roadsys
        import roadz
        S = 95.5
        M = S + off

        def verts(x0, x1):
            xs = [x0]
            while x1 - xs[-1] > 6.0:
                xs.append(xs[-1] + float(rng.choice([0.5, 1.0, 4.0, 6.0])))
            if x1 - xs[-1] < 0.5 and len(xs) > 1:
                xs.pop()
            return np.array(xs + [x1])
        xa, xb = verts(0.0, S), verts(S + gap, S + gap + 60.0)

        def kind(x):
            return np.where(x < M, 2, np.where(x > M, 0, at_m)).astype(np.int64)
        parts = [("a", xa), ("b", xb)]
        if rev[0]:
            parts[0] = ("a", xa[::-1].copy())
        if rev[1]:
            parts[1] = ("b", xb[::-1].copy())
        if order:
            parts = parts[::-1]
        keys = [(f, 0) for f, _x in parts]
        lines = [np.column_stack((x, np.zeros(len(x)))) for _f, x in parts]
        per = [(f, None, np.zeros(len(x)), kind(x), np.full(len(x), 20.0)) for f, x in parts]
        lls = [(ln[:, 0].copy(), ln[:, 1].copy()) for ln in lines]
        pool = {k: (Spec(7.0, "primary"), ln) for k, ln in zip(keys, lines)}
        mouths = [(0.0, 0.0, -1.0, 0.0, 20.0, "a", "a", 0.0, 0.0, False),
                  (M, 0.0, 1.0, 0.0, 12.0, mf, "a", 0.0, 0.0, True)]
        dec = tunnelrec._decide(lines, [f for f, _x in parts], [p[3] for p in per], mouths, False)
        if dec[2]:
            return None                     # (the legacy solve: nothing of the record's is published)
        got = (keys, lls, lines, [None], per, mouths) + tuple(dec[:2]) + tuple(dec[3:])
        frame = SimpleNamespace(enu_to_geodetic=lambda x, y, z: (np.asarray(x, np.float64), np.asarray(y, np.float64), z),
                                geodetic_to_enu=lambda la, lo, z: (la, lo, np.asarray(z, np.float64) + 0.0 * np.asarray(la)))
        tp = object.__new__(roads.TunnelProfiles)
        tp.frame, tp.raw, tp.ends, tp._drowned, tp._tls = frame, None, None, {}, threading.local()
        tp._ground = lambda xy: np.where(np.asarray(xy)[:, 0] < M, 30.0, 0.5)
        tp._ends_ground = lambda q: np.full(len(q), ends_z)
        tp._mark_drowned = lambda comp, pool: None

        def observed(_frame, xy, _hw, _level, _nm):
            f = "a" if abs(min(float(xy[0, 0]), float(xy[-1, 0]))) < 1e-9 else "b"
            return None if meas[f] is None else np.full(len(xy), meas[f])
        targets = []
        real = fast._ef.roadsys_end_lifts

        def lifts(plist, ends_g, *a):
            targets.extend(ends_g)
            return real(plist, ends_g, *a)
        with mock.patch.object(tunnelrec, "_prep", lambda *a, **k: got), mock.patch.object(roadsys, "TUNNELS", True), \
                mock.patch.object(roadz, "PROVIDER", SimpleNamespace(enabled=True, observed=observed)), \
                mock.patch.object(fast._ef, "roadsys_end_lifts", lifts):
            floors = tp._solve(list(keys), pool, {})
        staged = tp._tls.staged
        frames, holes, bare = [], [], []
        for i, k in enumerate(keys):
            secs, subs, _uw, hol = staged[k]
            x = lines[i][:, 0]
            for n, (a, b, kd) in enumerate(secs):
                if not kd:
                    continue
                self.assertGreater(b, a, "a covered section of zero length")
                for e, at in ((0, a), (1, b)):
                    if subs[n][3][e]:
                        frames.append(float(x[at]))
                    elif at in (0, len(x) - 1):
                        bare.append((i, at, float(x[at])))
                    if hol[n][e] > 0:
                        holes.append(float(x[at]))
                    self.assertEqual(hol[n][e] > 0, bool(subs[n][3][e]), "a hole exactly where a frame is")
        allx = np.unique(np.concatenate([ln[:, 0] for ln in lines]))
        # (a frame is a vertex: the last covered one or, against the part's direction, the first daylight one; a vertex
        # at M's own station reads either)
        lo, hi = float(allx[allx < M].max()), float(allx[allx > M].min())
        at_mouth = [f for f in frames if f > 1e-9]
        self.assertEqual(sorted(frames)[:1], [0.0], "the outer portal's frame")
        self.assertEqual(len(at_mouth), 1, f"one frame for the mouth: {frames}")
        self.assertTrue(lo - tunnelrec.OWN_M <= at_mouth[0] <= hi + tunnelrec.OWN_M, (at_mouth, lo, M, hi))
        self.assertEqual(sorted(holes), sorted(frames))
        # no hand-over but the outer portal's: a lift target only at the end at 0
        for i, tg in enumerate(targets):
            for e in (0, 1):
                self.assertEqual(bool(np.isfinite(tg[e])), abs(float(lines[i][-1 if e else 0][0])) < 1e-9, (i, e, tg))
        # a covered part end without a frame goes on in another part's covered end there
        for i, at, x in bare:
            self.assertTrue(any(j != i and abs(xj - x) < tunnelrec.OWN_M for j, _at, xj in bare), (i, at, x, bare))
        # one floor per joint
        ends = [(i, e, float(lines[i][-1 if e else 0][0]), float(floors[i][-1 if e else 0])) for i in range(2) for e in (0, 1)]
        for i, e, x, z in ends:
            for j, f, xj, zj in ends:
                if (i, e) < (j, f) and abs(x - xj) < tunnelrec.OWN_M:
                    self.assertEqual(z, zj, f"two floors at one joint: {z} / {zj}")
                    if meas["a"] is None or meas["b"] is None:
                        self.assertGreaterEqual(z, min(ends_z, 0.0) - 1e-9, "the record's height where not all measure")
        return frames

    def test_whole_invariant(self):
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        rng = np.random.default_rng(25953)
        offs = [0.0, 0.5, -0.5, 0.99, -0.99, 1.01, -1.01, 4.0, -4.0, 24.0, -24.0]
        built = fails = 0
        errs = []
        for trial in range(600):
            off = offs[trial] if trial < len(offs) else float(rng.choice(offs + [float(rng.uniform(-24.0, 24.0))] * 6))
            case = dict(off=off, gap=float(rng.choice([0.0, 0.0, 0.3, 0.9])), order=bool(rng.integers(2)),
                        rev=(bool(rng.integers(2)), bool(rng.integers(2))), mf=str(rng.choice(["a", "b"])),
                        at_m=int(rng.choice([0, 2])),
                        meas={"a": rng.choice([None, -3.0]), "b": rng.choice([None, -3.0, -5.0])},
                        ends_z=float(rng.choice([0.0, -1.0])))
            try:
                built += self.run_case(rng, **case) is not None
            except AssertionError as ex:
                fails += 1
                if len(errs) < 5:
                    errs.append(f"{case}: {ex}")
        self.assertEqual(fails, 0, f"{fails} of 600 cases; first: " + " || ".join(errs))
        self.assertGreater(built, 540, "the record builds these (a fallback is no answer here)")

    def test_codex_r259c_fixtures(self):
        """Codex's two probes: the mouth at 95 with the seam at 95.5 (the frame and the hole on one vertex, no lift
        target at the seam); coincident covered ends, only A measured at -3 m (one floor, the record's 0)."""
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        rng = np.random.default_rng(1)
        for order in (False, True):
            self.assertIsNotNone(self.run_case(rng, off=-0.5, gap=0.0, order=order, rev=(False, False), mf="a", at_m=2,
                                               meas={"a": None, "b": None}, ends_z=0.0))
            self.assertIsNotNone(self.run_case(rng, off=20.0, gap=0.0, order=order, rev=(False, False), mf="a", at_m=2,
                                               meas={"a": -3.0, "b": None}, ends_z=0.0))


class JointNetworks(unittest.TestCase):
    """(695, tq259, own adversarial pass after r259c) JointInvariant's rules on networks it does not reach: a main
    tunnel 0..L with up to two record gaps (0.3 to 40 m: shorter than a pool segment, one vertex inside, long), cut at
    one or two seams 0..24 m from a gap's mouth (a 2-vertex part between two seams), a perpendicular third part at
    the first seam (covered to its own outer portal, a daylight stub, covered then a gap, a gap then covered), a loop
    part leaving and meeting the seam again, lids (kind 1, a ground road over a mouth: _road_caps), a 255 past the last
    run, ends coincident or 0.3 / 0.9 m apart, every direction, a measured floor on any part. Through
    roads.TunnelProfiles._solve. Whenever the record builds the network:
      a covered section has a length; a hole exactly where a frame is; a covered section's end with no frame is a
      part end meeting another such end (the tube goes on); a joint's gap portal faces no tube going on;
      a frame of the main line lies within one pool segment (+ OWN_M) of a record mouth;
      a lift target only at an owned outer portal; one floor per joint (the record's unless all there measure);
    and the decision and the frames are the same whatever the parts' order in the list (the directions kept)."""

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

    def solve(self, net, order):
        """None (the legacy solve) or (frames {part: [vertex]}, the checks' data) for the parts in the list order."""
        from types import SimpleNamespace
        from unittest import mock
        import threading
        import fast
        import roads
        import roadsys
        import roadz
        parts = [net["parts"][o] for o in order]
        keys = [(f, o) for o, (f, _ln, _k, _m) in zip(order, parts)]
        lines = [ln for _f, ln, _k, _m in parts]
        per = [(f, None, np.zeros(len(ln)), k, np.full(len(ln), 20.0)) for f, ln, k, _m in parts]
        lls = [(ln[:, 0].copy(), ln[:, 1].copy()) for ln in lines]
        pool = {k: (Spec(7.0, "primary"), ln) for k, ln in zip(keys, lines)}
        dec = tunnelrec._decide(lines, [p[0] for p in per], [p[3] for p in per], net["mouths"], False)
        if dec[2]:
            return None
        own, groups = dec[0], dec[4]
        got = (keys, lls, lines, [None], per, net["mouths"]) + tuple(dec[:2]) + tuple(dec[3:])
        frame = SimpleNamespace(enu_to_geodetic=lambda x, y, z: (np.asarray(x, np.float64), np.asarray(y, np.float64), z),
                                geodetic_to_enu=lambda la, lo, z: (la, lo, np.asarray(z, np.float64) + 0.0 * np.asarray(la)))
        tp = object.__new__(roads.TunnelProfiles)
        tp.frame, tp.raw, tp.ends, tp._drowned, tp._tls = frame, None, None, {}, threading.local()
        tp._ground = lambda xy: np.full(len(xy), 10.0)
        tp._ends_ground = lambda q: np.full(len(q), net["ends_z"])
        tp._mark_drowned = lambda comp, pool: None
        tp._hw = {"g": 3.5}
        ground = {"g": [net["road"]]} if net["road"] is not None else {}
        by = {np.ascontiguousarray(ln[:, :2], np.float64).tobytes(): m for _f, ln, _k, m in parts}

        def observed(_frame, xy, _hw, _level, _nm):
            m = by[np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2]).tobytes()]
            return None if m is None else np.full(len(xy), m)
        targets = []
        real = fast._ef.roadsys_end_lifts

        def lifts(plist, ends_g, *a):
            targets.extend(ends_g)
            return real(plist, ends_g, *a)
        with mock.patch.object(tunnelrec, "_prep", lambda *a, **k: got), mock.patch.object(roadsys, "TUNNELS", True), \
                mock.patch.object(roadz, "PROVIDER", SimpleNamespace(enabled=True, observed=observed)), \
                mock.patch.object(fast._ef, "roadsys_end_lifts", lifts):
            floors = tp._solve(list(keys), pool, ground)
        staged = tp._tls.staged
        frames, bare, jframes = {}, [], []
        where = {ie: gi for gi, g in enumerate(groups) for ie in g}
        for i, k in enumerate(keys):
            secs, subs, _uw, hol = staged[k]
            self.assertTrue(np.isfinite(floors[i]).all())
            last = len(lines[i]) - 1
            for n, (a, b, kd) in enumerate(secs):
                if not kd:
                    continue
                self.assertGreater(b, a, "a covered section of zero length")
                for e, at in ((0, a), (1, b)):
                    self.assertEqual(hol[n][e] > 0, bool(subs[n][3][e]), "a hole exactly where a frame is")
                    if subs[n][3][e]:
                        frames.setdefault(order[i], []).append(at)
                        if at in (0, last) and own[i][1 if at else 0] is None:
                            jframes.append(where[(i, 1 if at else 0)])
                    elif (n > 0 and secs[n - 1][2]) if e == 0 else (n + 1 < len(secs) and secs[n + 1][2]):
                        pass                                    # (a lid going on as a tube: no portal between)
                    else:
                        self.assertIn(at, (0, last), "a covered section's end inside a part with no frame, next to daylight")
                        bare.append((i, 1 if at else 0))
        # a covered part end without a frame goes on in another part's (or its own other end's: a loop) covered end
        for i, e in bare:
            self.assertTrue(any(ie != (i, e) and where[ie] == where[(i, e)] for ie in bare), ("a tube's bare end", order[i], e))
        for gi in jframes:
            self.assertFalse(any(where[ie] == gi for ie in bare), "a joint's gap portal facing a tube that goes on")
        # the main line's frames: each within one pool segment (+ OWN_M) of a record mouth
        # (the segments at the frame's vertex: its own part's and, at a part end, those of the ends meeting it: a
        # run ending inside another part's last segment has its frame on the joint)
        def seg_at(i, at):
            ln = lines[i]
            out = [float(np.hypot(*(ln[j + 1] - ln[j]))) for j in (at - 1, at) if 0 <= j < len(ln) - 1]
            if at in (0, len(ln) - 1):
                for j, f in groups[where[(i, 1 if at else 0)]]:
                    out.append(float(np.hypot(*(lines[j][-1] - lines[j][-2]) if f else (lines[j][1] - lines[j][0]))))
            return max(out)
        for i in range(len(keys)):
            if order[i] not in net["main"]:
                continue
            x = lines[i][:, 0]
            for at in frames.get(order[i], []):
                seg = seg_at(i, at)
                d = min(abs(float(x[at]) - b) for b in net["marks"]["main"])
                self.assertLessEqual(d, seg + tunnelrec.OWN_M + 1e-9, ("a frame off every record mouth", float(x[at])))
        # a lift target only at an owned outer portal
        for i, tg in enumerate(targets):
            for e in (0, 1):
                self.assertEqual(bool(np.isfinite(tg[e])), own[i][e] is not None, (order[i], e, tg))
        # one floor per joint, the record's unless every part there is measured
        for g in groups:
            zs = {float(floors[i][-1 if e else 0]) for i, e in g}
            self.assertEqual(len(zs), 1, f"floors at one joint: {sorted(zs)}")
            if len(g) > 1 and any(parts[i][3] is None for i, _e in g):
                self.assertGreaterEqual(min(zs), min(net["ends_z"], 0.0) - 1e-9, "the record's height where not all measure")
        return {o: sorted(v) for o, v in frames.items()}

    def test_whole_invariant(self):
        import fast
        if not fast.AVAILABLE:
            self.skipTest("earthfast")
        rng = np.random.default_rng(25957)
        built = fails = 0
        errs = []
        for trial in range(1500):
            net = self.network(rng)
            n = len(net["parts"])
            orders = [list(range(n)), list(range(n))[::-1]] + ([[1, 2, 0][:n] if n == 3 else [1, 0, 3, 2][:n]] if n > 2 else [])
            try:
                got = [self.solve(net, o) for o in orders]
                self.assertTrue(all(g == got[0] for g in got), f"the list order decides: {got}")
                built += got[0] is not None
            except AssertionError as ex:
                fails += 1
                if len(errs) < 4:
                    errs.append(f"trial {trial} {[(f, ln[[0, -1]].tolist(), k.tolist(), m) for f, ln, k, m in net['parts']]}: {ex}")
        self.assertEqual(fails, 0, f"{fails} of 1500 networks; first: " + " || ".join(errs))
        self.assertGreater(built, 600, "the record builds these (a fallback is no answer here)")


class RecordHasNoJoints(unittest.TestCase):
    """(695, tq259 round 12, Codex r259d-roadfix F1-F4: THE CUT) The record path has no joints: tunnelrec builds a
    network only when it is exactly ONE pool part whose ends are over JOIN_M apart and whose every covered end owns
    the record's outer portal; every other network is the legacy solve, whole. So nothing after _decide (the joint
    floors, the lift's nodes, roads._tie_beside in _chain_solve, the staged frames and holes, the mesh's clip) can
    move or split a joint: there is none. The whole invariant, on JointNetworks' networks (seams 0..24 m from a gap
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
        return JointNetworks.network(self, rng)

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
        self.assertEqual(D([A], ["a"], [np.array([2, 2, 0])], [m(0.0, 0.0, 20.0, "a")])[2], [])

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
        self.assertEqual(fails, 0, f"{fails} solo parts; first: " + " || ".join(errs))
        self.assertGreater(built, 100, "the record builds these (a fallback is no answer here)")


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
        # a joint: another part's end within OWN_M (its own end free in turn unless owned)
        self.assertEqual(D([self.A, self.B], ["a", "a"], [cov(3), cov(2)], [self.m(0.0), self.m(150.0)])[2], [])
        far = self.B + [tunnelrec.OWN_M + 0.01, 0.0]
        self.assertEqual(D([self.A, far], ["a", "a"], [cov(3), cov(2)], [self.m(0.0), self.m(far[-1][0])])[2], [(0, 1), (1, 0)])
        # a daylight end (the record's kinds 0 there: a stub, a gap) needs no portal
        self.assertEqual(D([self.A], ["a"], [np.array([2, 2, 0])], [self.m(0.0)])[2], [])
        # a 255 end (a hair past the run) takes its neighbour's kind: covered, free
        self.assertEqual(D([self.A], ["a"], [np.array([2, 2, 255])], [self.m(0.0)])[2], [(0, 1)])
        # a loop: the part's own other end meets it
        loop = np.array([[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [0.0, 0.0]])
        self.assertEqual(D([loop], ["a"], [cov(4)], [])[2], [])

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
