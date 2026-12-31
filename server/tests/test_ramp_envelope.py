"""grading.ramp_envelope: the roads round a raised one come up to it at RAMP_GRADE; here, its nodes on another road's
middle (a side road joining it), the part that asks every node which roads it lies on."""
import os
import sys
import types
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading  # noqa: E402

STREET = types.SimpleNamespace(cls="residential")


def plan(xy, z, half=3.0, abut=(False, False)):
    return grading.Plan(np.asarray(xy, np.float64), np.asarray(z, np.float64), half, abut)


def along_x(y, z=0.0, x0=0.0, x1=100.0):
    xs = np.arange(x0, x1 + 1e-9, 10.0)
    return plan(np.c_[xs, np.full(len(xs), y)], np.full(len(xs), z))


class SideRoadOnAMiddleTest(unittest.TestCase):
    def setUp(self):
        # a street along x on the ground; a raised side road (3 m) ending on its middle at x = 50; a street whose box
        # the node is in but that passes 20 m from it; a street far away
        side = plan([(50.0, 0.5), (50.0, 30.0), (50.0, 60.0)], [3.0, 3.0, 3.0])
        diagonal = plan([(20.0, 30.0), (50.0, 20.0), (80.0, -30.0)], [0.0, 0.0, 0.0])
        self.plans = [("main", along_x(0.0)), ("side", side), ("diagonal", diagonal), ("far", along_x(500.0))]
        self.specs = [STREET] * 4
        grading.ramp_envelope(self.plans, self.specs, [1])
        self.z = {fid: np.asarray(p.z, np.float64) for fid, p in self.plans}

    def test_the_road_it_joins_comes_up_to_it_and_ramps_away(self):
        x = np.arange(0.0, 100.0 + 1e-9, 10.0)
        np.testing.assert_allclose(self.z["main"], np.maximum(0.0, 3.0 - grading.RAMP_GRADE * np.abs(x - 50.0)),
                                   atol=1e-9)

    def test_the_raised_road_stays(self):
        np.testing.assert_allclose(self.z["side"], [3.0, 3.0, 3.0])

    def test_a_road_only_near_it_and_a_road_far_away_stay(self):
        np.testing.assert_array_equal(self.z["diagonal"], [0.0, 0.0, 0.0])
        np.testing.assert_array_equal(self.z["far"], np.zeros(11))

    def test_a_road_of_two_points_has_no_middle_to_join(self):
        short = plan([(0.0, 0.0), (100.0, 0.0)], [0.0, 0.0])
        plans = [("short", short), ("side", plan([(50.0, 0.5), (50.0, 30.0), (50.0, 60.0)], [3.0, 3.0, 3.0]))]
        grading.ramp_envelope(plans, [STREET, STREET], [1])
        np.testing.assert_array_equal(np.asarray(plans[0][1].z), [0.0, 0.0])

    def test_no_roads_but_the_raised_one(self):
        plans = [("side", plan([(50.0, 0.5), (50.0, 30.0)], [3.0, 3.0]))]
        grading.ramp_envelope(plans, [STREET], [0])
        np.testing.assert_array_equal(np.asarray(plans[0][1].z), [3.0, 3.0])


class StreetUnderABridgeTest(unittest.TestCase):
    # a motorway that ends at its bridge's abutment 4 m from the street it crosses, 3.5 m over it (Perth's Mitchell
    # Freeway): the street, raised past its own steep end, is not held down at the one vertex beside that abutment
    def z(self, abut, y=4.0, over=3.5, cls="motorway", raised=0.0):
        motorway = plan([(50.0, y), (50.0, 30.0), (50.0, 60.0)], [over + raised] * 3, 6.0, (abut, False))
        street = along_x(0.0)
        street.z[0] = 8.0
        plans = [("street", street), (cls, motorway)]
        grading.ramp_envelope(plans, [STREET, cls and types.SimpleNamespace(cls=cls)], [0], (),
                              [np.zeros(11), np.full(3, over)])
        return np.asarray(plans[0][1].z)

    def test_not_held_down_under_the_bridge(self):
        ramp = 8.0 - grading.RAMP_GRADE * np.arange(0.0, 101.0, 10.0)
        np.testing.assert_allclose(self.z(True), ramp, atol=1e-9)

    def test_a_road_joining_it_there_holds_it_down(self):
        self.assertEqual(self.z(False)[5], 0.0)
        self.assertEqual(self.z(True, 0.5)[5], 0.0)     # (its end on the street: a junction at the bridge)

    def test_a_bridge_end_at_the_streets_level_meets_it(self):
        # (Porte Maillot: also where the approach was raised since; its height before any ramp counts)
        self.assertEqual(self.z(True, over=0.0)[5], 0.0)
        self.assertEqual(self.z(True, over=0.0, raised=3.0)[5], 0.0)
        # (an approach that is raised with the streets round it stays joined to them)
        np.testing.assert_array_equal(self.z(True, cls="primary"), self.z(False, cls="primary"))

    def test_a_road_without_a_spec_is_no_freeway(self):
        # (nothing says that it is never raised: as any other road, and no error)
        np.testing.assert_array_equal(self.z(True, cls=None), self.z(True, cls="primary"))


class DippedSlipRoadTest(unittest.TestCase):
    """GitHub #1329, Sao Paulo's 23 de Maio: a trunk and the slip road leaving it at a gore, both dipped under a deck
    after the first envelope. The second envelope's floor (the plans before any ramp, taken before the dips) stood the
    slip road back at its undipped 7 m, a 7 m step at the gore; its floor no higher than the plans now keeps the dip."""

    def setUp(self):
        self.trunk = types.SimpleNamespace(cls="trunk", link=False, subclass=None)
        self.slip = types.SimpleNamespace(cls="trunk", link=True, subclass="link")

    def run_envelope(self, floor_now):
        xs = np.arange(0.0, 100.0 + 1e-9, 10.0)
        trunk = plan(np.c_[xs, np.zeros(len(xs))], np.zeros(len(xs)), 8.0)          # dipped: 0 m (was 7)
        slip = plan(np.c_[xs[:6] + 100.0, np.linspace(0.0, 15.0, 6)], np.zeros(6), 6.0)   # dipped too, from the gore
        # (and a street raised 3 m over the trunk's other end: a broken node at a trunk, so the envelope's ceiling and
        # floor are laid)
        street = plan([(0.0, 0.0), (0.0, -30.0), (0.0, -60.0)], [3.0, 3.0, 3.0])
        before = [np.full(len(xs), 7.0), np.full(6, 7.0), np.full(3, 3.0)]   # (the floor: 7 m up before the dips)
        plans = [("trunk", trunk), ("slip", slip), ("street", street)]
        floor = grading._floor_now(before, plans) if floor_now else before
        grading.ramp_envelope(plans, [self.trunk, self.slip, STREET], [1, 2], (), floor)
        return np.asarray(plans[1][1].z, np.float64)

    def test_the_slip_road_keeps_its_dip(self):
        z = self.run_envelope(True)
        self.assertLess(float(z[0]), 0.05, "at the trunk's height at the gore")

    def test_the_old_floor_stood_it_back_up(self):
        self.assertGreater(float(self.run_envelope(False)[0]), 6.0)

    def test_floor_now_is_the_lower_of_the_two(self):
        plans = [("a", plan([(0.0, 0.0), (10.0, 0.0)], [1.0, 5.0])), ("b", plan([(0.0, 0.0), (10.0, 0.0)], [2.0, 2.0]))]
        got = grading._floor_now([np.array([3.0, 3.0]), np.array([1.0, 2.0, 3.0])], plans)
        np.testing.assert_array_equal(got[0], [1.0, 3.0])
        np.testing.assert_array_equal(got[1], [1.0, 2.0, 3.0], "another length: as it was")


if __name__ == "__main__":
    unittest.main()


class LiftedFreewayTest(unittest.TestCase):
    """GitHub #1496 (FREEWAY_LONG_LIFT): a motorway raised onto a long deck's abutment (lifted) is no ceiling at its
    nodes but a floor, as a raised road's: the link joining it comes up to it, the motorway itself is never moved. A link
    placed beside the motorway's lanes, its end 4.6 m off the motorway's own end (the A1's westbound diverge at Pitesti),
    joins it too."""

    def setUp(self):
        self.mway = types.SimpleNamespace(cls="motorway", link=False, subclass=None)
        self.slip = types.SimpleNamespace(cls="motorway", link=True, subclass="link")

    def run_envelope(self, lifted, slip_start=(100.0, 0.0)):
        xs = np.arange(0.0, 100.0 + 1e-9, 10.0)
        mway = plan(np.c_[xs, np.zeros(len(xs))], 7.0 * xs / 100.0, 8.0)    # raised onto its deck at x = 100
        slip = plan(np.c_[np.linspace(slip_start[0], slip_start[0] + 150.0, 16), np.full(16, slip_start[1]) +
                          np.linspace(0.0, 40.0, 16)], np.zeros(16), 4.0)      # on the ground, leaving it there
        plans = [("mway", mway), ("slip", slip)]
        floor = [np.zeros(len(xs)), np.zeros(16)]
        grading.ramp_envelope(plans, [self.mway, self.slip], [0], (), floor, lifted)
        return np.asarray(plans[0][1].z, np.float64), np.asarray(plans[1][1].z, np.float64)

    def test_a_link_comes_up_to_the_lifted_motorway(self):
        mz, sz = self.run_envelope({0})
        np.testing.assert_allclose(mz, 7.0 * np.arange(0.0, 101.0, 10.0) / 100.0)     # (never moved)
        self.assertAlmostEqual(float(sz[0]), 7.0, places=6)
        self.assertTrue(np.all(np.diff(sz[:8]) <= 1e-9))            # (falling away from it)
        self.assertGreaterEqual(float(sz.min()), 0.0)

    def test_without_the_lift_a_motorway_node_stays_a_ceiling(self):
        _mz, sz = self.run_envelope(set())
        np.testing.assert_array_equal(sz, np.zeros(16))

    def test_a_link_placed_beside_the_lanes_joins_too(self):
        _mz, sz = self.run_envelope({0}, slip_start=(97.0, 3.5))   # (4.6 m off the motorway's end, no node of its)
        self.assertGreater(float(sz[0]), 6.0)
        _mz, sz = self.run_envelope(set(), slip_start=(97.0, 3.5))
        np.testing.assert_array_equal(sz, np.zeros(16))


class LiftedFreewayJoinsOnlyItsLinksTest(unittest.TestCase):
    """Review of PR #1502: the widened join round a lifted freeway took any road end within RAMP_NODE_M + half of it by
    distance alone: a street ending under it or beside it was brought up to it, and a held road's node was moved."""

    def setUp(self):
        self.mway = types.SimpleNamespace(cls="motorway", link=False, subclass=None)
        self.slip = types.SimpleNamespace(cls="motorway", link=True, subclass="link")

    def run_envelope(self, other, spec, held=()):
        xs = np.arange(0.0, 100.0 + 1e-9, 10.0)
        mway = plan(np.c_[xs, np.zeros(len(xs))], 7.0 * xs / 100.0, 8.0)
        plans = [("mway", mway), ("other", other)]
        floor = [np.zeros(len(xs)), np.zeros(len(other.xy))]
        grading.ramp_envelope(plans, [self.mway, spec], [0], held, floor, {0})
        return np.asarray(plans[1][1].z, np.float64)

    def across(self):       # (ending 3.5 m off the motorway's lanes at x = 97, running away across them)
        return plan(np.c_[np.full(16, 97.0), np.linspace(3.5, 153.5, 16)], np.zeros(16), 4.0)

    def test_a_street_ending_beside_it_stays_down(self):
        np.testing.assert_array_equal(self.run_envelope(self.across(), STREET), np.zeros(16))

    def test_a_link_leaving_across_it_stays_down(self):
        np.testing.assert_array_equal(self.run_envelope(self.across(), self.slip), np.zeros(16))

    def test_a_link_along_it_still_joins(self):
        along = plan(np.c_[np.linspace(97.0, 247.0, 16), 3.5 + np.linspace(0.0, 40.0, 16)], np.zeros(16), 4.0)
        self.assertGreater(float(self.run_envelope(along, self.slip)[0]), 6.0)

    def test_a_held_road_is_not_joined(self):
        along = plan(np.c_[np.linspace(97.0, 247.0, 16), 3.5 + np.linspace(0.0, 40.0, 16)], np.zeros(16), 4.0)
        np.testing.assert_array_equal(self.run_envelope(along, self.slip, held={1}), np.zeros(16))


class FreewayRampsOwnRoadsTest(unittest.TestCase):
    """Review of PR #1502: _apply_freeway_ramps lifted every motorway plan within FREEWAY_RAMP_ON_M of a landing's
    approach line, so another carriageway or a freeway crossing over or under it there was lifted too. Only the
    landing chain's own features (any piece or map-cell copy of them) are."""

    def lift(self, plans):
        mway = types.SimpleNamespace(cls="motorway", link=False, subclass=None)
        ap = np.c_[np.linspace(0.0, 100.0, 11), np.zeros(11)]
        arc = np.linspace(0.0, 100.0, 11)
        ramps = [(ap, arc, 7.0 * arc / 100.0, frozenset({"100"}))]
        me = types.SimpleNamespace(_freeway_ramps=lambda key, near: ramps)
        raised = grading._Planner._apply_freeway_ramps(me, "k", plans, [mway] * len(plans))
        return raised, [np.asarray(p.z, np.float64) for _f, p in plans]

    def test_only_the_landings_own_roads(self):
        xs = np.arange(0.0, 100.0 + 1e-9, 10.0)
        own = plan(np.c_[xs, np.zeros(len(xs))], np.zeros(len(xs)), 8.0)
        own_piece = plan(np.c_[xs, np.full(len(xs), 1.0)], np.zeros(len(xs)), 8.0)
        other = plan(np.c_[xs, np.full(len(xs), 2.0)], np.zeros(len(xs)), 8.0)        # (another way, 2 m off)
        under = plan(np.c_[np.full(11, 90.0), np.linspace(-50.0, 50.0, 11)], np.zeros(11), 8.0)  # (crossing it)
        raised, zs = self.lift([("100", own), ("100#3/4", own_piece), ("200", other), ("300", under)])
        self.assertEqual(raised, {0, 1})
        self.assertAlmostEqual(float(zs[0][-1]), 7.0)
        self.assertAlmostEqual(float(zs[1][-1]), 7.0)
        np.testing.assert_array_equal(zs[2], np.zeros(len(xs)))
        np.testing.assert_array_equal(zs[3], np.zeros(11))


    def test_no_landing_asked_for_nothing(self):
        # A cell with no road a ramp could raise asks for no landing; one with such a road is asked only for landings
        # of its own way that come near it.
        xs = np.arange(0.0, 100.0 + 1e-9, 10.0)
        own = plan(np.c_[xs, np.zeros(len(xs))], np.zeros(len(xs)), 8.0)
        mway = types.SimpleNamespace(cls="motorway", link=False, subclass=None)
        street = types.SimpleNamespace(cls="residential", link=False, subclass=None)
        seen = []

        def ramps(key, near):
            seen.append([near(np.c_[xs + dx, np.zeros(len(xs))], frozenset({f}))
                         for dx, f in ((0.0, "100"), (0.0, "200"), (5000.0, "100"))])
            return []
        me = types.SimpleNamespace(_freeway_ramps=ramps)
        grading._Planner._apply_freeway_ramps(me, "k", [("100", own)], [street])
        self.assertEqual(seen, [])
        grading._Planner._apply_freeway_ramps(me, "k", [("100#1/2", own)], [mway])
        self.assertEqual(seen, [[True, False, False]])


    def test_a_landing_not_asked_for_raises_nothing(self):
        # Every ramp left out is one that lifts no plan: with all of them the same plans rise as much. Plans near the
        # edge of a landing's reach among them (FREEWAY_RAMP_ON_M).
        rng = np.random.default_rng(8)
        mway = types.SimpleNamespace(cls="motorway", link=False, subclass=None)
        street = types.SimpleNamespace(cls="residential", link=False, subclass=None)
        lifted = left = 0
        for _ in range(300):
            ramps = []
            for _k in range(3):
                ap = rng.uniform(-60.0, 60.0, 2) + np.cumsum(rng.normal(8.0, 3.0, (8, 2)), axis=0)
                arc = np.r_[0.0, np.cumsum(np.hypot(*np.diff(ap, axis=0).T))]
                ramps.append((ap, arc, np.linspace(5.0, 1.0, 8), frozenset({str(rng.integers(3))})))
            rows, specs = [], []
            for _k in range(5):
                ap = ramps[rng.integers(3)][0]
                off = np.array([1.0, -1.0]) / np.sqrt(2.0) * grading.FREEWAY_RAMP_ON_M * rng.choice([0.5, 0.99, 1.01, 3.0])
                xy = ap + off if rng.random() < 0.8 else rng.uniform(-400.0, 400.0, 2) + ap
                rows.append((f"{rng.integers(3)}#1/2", plan(xy, np.zeros(8))))
                specs.append(mway if rng.random() < 0.8 else street)
            out = []
            for skip in (True, False):
                asked = []

                def of(key, near):
                    asked.extend(r for r in ramps if not skip or near(r[0], r[3]))
                    return asked
                plans = list(rows)
                raised = grading._Planner._apply_freeway_ramps(types.SimpleNamespace(_freeway_ramps=of), "k", plans, specs)
                out.append((raised, [np.asarray(p.z).tolist() for _f, p in plans]))
                left += skip and 3 - len(asked)
            self.assertEqual(out[0], out[1])
            lifted += len(out[0][0])
        self.assertGreater(lifted, 100)
        self.assertGreater(left, 100)


class ForkedOverpassTest(unittest.TestCase):
    """A motorway over a trunk road: a slip road's deck leaves the motorway's on the overpass."""
    AP = np.c_[-np.arange(0.0, 301.0, 20.0), np.zeros(16)]

    def ramp(self, parts, near=False, beside=[]):
        """The motorway's ramp at the end (0, 0) of a deck of these parts."""
        def cell(k, ground=True):
            return {"bridges": parts + beside, "bridge_cls": ["motorway"] * len(parts + beside), "ends": np.array([b[e] for b in parts for e in (0, -1)]),
                    "end_of": [i for i in range(len(parts)) for _ in (0, 1)]}
        me = types.SimpleNamespace(
            frame=types.SimpleNamespace(enu_to_geodetic=lambda x, y, z: (39.0 + np.asarray(y) / 111000.0,
                                                                         -76.0 + np.asarray(x) / 86000.0, 0.0 * np.asarray(x))),
            _cell_enu=cell, _crossed_near_end=lambda xy, m: near,
            _end_lift=lambda xy: (7.5, [], [(self.AP, 8.0)], False))
        for f in ("_deck_chain", "_bridges_of", "_none_dips"):
            setattr(me, f, types.MethodType(getattr(grading._Planner, f), me))
        return grading._Planner._freeway_ramp_calc(me, self.AP, "motorway")

    def test_rises_where_the_road_under_cannot_dip(self):
        a, b = np.array([[0.0, 0.0], [40.0, 0.0]]), np.array([[40.0, 0.0], [80.0, 0.0]])
        slip = np.array([[40.0, 0.0], [70.0, 12.0]])
        arc, add = self.ramp([a, b, slip])
        self.assertAlmostEqual(float(add[0]), 7.5)
        self.assertAlmostEqual(float(add[-1]), 0.0, delta=0.05)
        self.assertLess(float((-np.diff(add) / np.diff(arc)).max()), grading.RAMP_GRADE + 0.02)
        # one span, or two in a row: the road under dips, the motorway stays
        self.assertIsNone(self.ramp([a]))
        self.assertIsNone(self.ramp([a, b], near=True))
        # the other carriageway a single span: the road under dips for that one, and for both
        self.assertIsNone(self.ramp([a, b, slip], beside=[np.array([[0.0, -18.0], [80.0, -18.0]])]))
        self.assertIsNotNone(self.ramp([a, b, slip], beside=[np.array([[0.0, -90.0], [80.0, -90.0]])]))
        # a longer deck that forks is an interchange's: as before, a viaduct crossed near its end alone
        far = np.array([[80.0, 0.0], [180.0, 0.0]])
        self.assertIsNone(self.ramp([a, b, far, slip], near=True))
        viaduct = np.array([[80.0, 0.0], [600.0, 0.0]])
        self.assertIsNone(self.ramp([a, b, viaduct]))
        self.assertIsNotNone(self.ramp([a, b, viaduct], near=True))


class ProjectOnTest(unittest.TestCase):
    def test_arc_and_offset(self):
        line = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]])
        arc = np.array([0.0, 10.0, 20.0])
        s, off = grading._project_on(np.array([[5.0, 2.0], [12.0, 5.0], [-3.0, 0.0]]), line, arc)
        np.testing.assert_allclose(s, [5.0, 15.0, 0.0])
        np.testing.assert_allclose(off, [2.0, 2.0, 3.0])
