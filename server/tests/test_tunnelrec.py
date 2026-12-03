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


class RecordJoints(unittest.TestCase):
    """(694, tq257, Codex r238b #5) tunnelrec._joints: the one answer solve's stub rule, hand-over and portals read."""

    A = np.array([[0.0, 0.0], [100.0, 0.0]])            # ends at (100, 0) going east
    B_STRAIGHT = np.array([[100.0, 0.0], [200.0, 0.0]])
    B_PERP = np.array([[100.0, 0.0], [100.0, 100.0]])   # starts at A's end going north

    def test_cases(self):
        J = tunnelrec._joints
        east = (100.0, 0.0, 1.0, 0.0, 30.0, "a")
        # straight on, no portal: a joint at the shared end only
        self.assertEqual(J([self.A, self.B_STRAIGHT], ["a", "a"], []), [(False, True), (True, False)])
        # perpendicular part sharing the end, the record's portal facing out of A: A's end is a portal, B's a joint
        # (the portal does not face out of B: its way out there is south)
        self.assertEqual(J([self.A, self.B_PERP], ["a", "b"], [east]), [(False, False), (True, False)])
        self.assertEqual(J([self.A, self.B_PERP], ["a", "a"], [east]), [(False, False), (True, False)])
        # a portal of another feature, or facing into A, or past MOUTH_NEAR_M: not A's
        for m in [(100.0, 0.0, 1.0, 0.0, 30.0, "b"), (100.0, 0.0, -1.0, 0.0, 30.0, "a"),
                  (100.0 - tunnelrec.MOUTH_NEAR_M - 0.01, 0.0, 1.0, 0.0, 30.0, "a")]:
            self.assertEqual(J([self.A, self.B_PERP], ["a", "b"], [m])[0], (False, True), m)
        near = (100.0 - tunnelrec.MOUTH_NEAR_M + 0.01, 0.0, 1.0, 0.0, 30.0, "a")
        self.assertEqual(J([self.A, self.B_PERP], ["a", "b"], [near])[0], (False, False))
        # a lone part: both ends portals with or without the record's portals
        self.assertEqual(J([self.A], ["a"], [east]), [(False, False)])
        self.assertEqual(J([self.A], ["a"], []), [(False, False)])

    def test_whole_invariant_over_random_networks(self):
        """For random networks and portals: an end is joined iff another part's end is within JOIN_M and no portal of
        its feature within MOUTH_NEAR_M faces out of it (brute force); the answer does not depend on the portals'
        order; portals only ever turn joints into portals."""
        rng = np.random.default_rng(2575)
        J = tunnelrec._joints
        for trial in range(300):
            n = int(rng.integers(1, 5))
            pts = rng.choice([0.0, 1.0, 50.0], (n, 2, 2)) + rng.choice([0.0, 0.5, 3.0], (n, 2, 2))
            lines = [np.array(p) for p in pts]
            feats = [str(rng.choice(["a", "b"])) for _ in range(n)]
            ms = []
            for _ in range(int(rng.integers(0, 4))):
                ang = float(rng.uniform(0.0, 2.0 * np.pi))
                c = lines[int(rng.integers(0, n))][int(rng.integers(0, 2))] + rng.choice([0.0, 2.0, 7.0], 2)
                ms.append((float(c[0]), float(c[1]), float(np.cos(ang)), float(np.sin(ang)), 10.0, str(rng.choice(["a", "b"]))))
            got = J(lines, feats, ms)
            self.assertEqual(J(lines, feats, ms[::-1]), got)
            bare = J(lines, feats, [])
            for i, ln in enumerate(lines):
                for e in (0, 1):
                    p = ln[-1] if e else ln[0]
                    met = any(j != i and min(np.hypot(*(lines[j][0] - p)), np.hypot(*(lines[j][-1] - p))) < tunnelrec.JOIN_M
                              for j in range(n))
                    w = tunnelrec._out_way(ln, bool(e))
                    faced = w is not None and any(f == feats[i] and np.hypot(mx - p[0], my - p[1]) < tunnelrec.MOUTH_NEAR_M
                                                  and dx * w[0] + dy * w[1] > tunnelrec.PORTAL_FACE_COS
                                                  for mx, my, dx, dy, _r, f in ms)
                    self.assertEqual(got[i][e], met and not faced, (trial, i, e))
                    self.assertTrue(bare[i][e] or not got[i][e])

    def test_solve_reads_only_joints(self):
        """Every joint test of solve (stub, hand-over, portals) goes through _joints: no distance-only joint left."""
        import inspect
        src = inspect.getsource(tunnelrec.solve)
        self.assertIn("_joints(", src)
        self.assertNotIn("JOIN_M", src)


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
        # (694, tq257) one question per tunnel END: "tun" ends 0 / 1, "rec" ends 2 / 3 (blob: the questions only)
        qll = (("tun", 40.0, -74.0), ("tun", 39.9999, -74.0), ("rec", 40.0005, -74.0), ("rec", 40.0006, -74.0))
        import struct
        blob = b"RSKC" + struct.pack("<Q", 4) + b"".join(struct.pack("<Q", len(f)) + f.encode() + struct.pack("<dd", a, b)
                                                       for f, a, b in qll) + struct.pack("<Q", 0)

        def line(*tuns, hand_m=40.0):
            extra = roadsys._legacy_run((np.ones(6), inf, hand_m, qll, list(tuns), [], blob), np.arange(6))
            return (np.zeros((6, 2)), la, lo, np.full(6, 5.0), 4.0, np.ones(6), np.ones(6), np.zeros(6), np.ones(6)) + extra
        # "tun" nearest (1 m, its mouth on the line), "rec" farther (200 m along: past its fade, its mouth too)
        near = (1.0, 0, 0, 1, np.full(6, 1.0), np.zeros(6), inf, inf, inf)
        other = (200.0, 0, 2, 3, np.full(6, 200.0), np.full(6, 200.0), inf, inf, inf)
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
        a = (125.0, 0, 0, 1, np.full(6, 125.0), np.full(6, 125.0), inf, inf, inf)
        b = (130.0, 0, 2, 3, np.full(6, 130.0), np.full(6, 130.0), inf, inf, inf)
        lines[:] = [line(a, b, hand_m=200.0)]
        part = roadsys.pins_near(40.0, -74.0, 40.0005, -74.0, 5.0, None, today, legacy=lambda f, a, b: f == "tun")
        u = 1.0 - 130.0 / 200.0
        self.assertTrue(part)
        self.assertAlmostEqual(float(part[0][2][0]), round(-2.0 * round(u * u * (3.0 - 2.0 * u), 4), 4), places=4)
        far = (roadsys.LEGACY_REACH_M + 1.0, 0, 2, 3, np.full(6, 300.0), np.full(6, 300.0), np.full(6, 300.0), inf, inf)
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
