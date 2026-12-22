"""The bridge-ahead lane (tq304; deckspans.lane_pick, LaneJobs, Spans.lane, earthd Connection.bridge_lane, warm_first):
a bridge's road tile on the car's path is started before older queued tiles; scheduling only (no tile added, the
message's other fields and every job argument as without it), off by BNGE_BRIDGE_LANE=0. Its one rule (Codex r304 P2):
it names only a tile the native scheduler starts anyway on this same pose's rules (this pose's car route, no ground
build, no generation swap), at most LANE_MAX of its starts in flight until the tracker retires them.

The scheduler tests drive the real roads.GeoTracker and native road_geo; TrackerHarness(old_rule=True) runs r1's rule
(the last pose's route, the cap counted from the Spans snapshot, no swap gate, the tile's route distance as the only
lookahead) so each regression test shows its scenario breaking r1 (fail-first) and holding now."""
import ast
import asyncio
import contextlib
import math
import queue
import re
import sys
import types
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import deckspans  # noqa: E402
import geotiles  # noqa: E402
import roads  # noqa: E402
from test_roads import FRAME, features  # noqa: E402

MPH = 0.44704


def segs_along(x0, y0, x1, y1, n=8):
    """(n, 4) steps of the straight piece (x0, y0) -> (x1, y1)."""
    t = np.linspace(0.0, 1.0, n + 1)
    px, py = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
    return np.stack([px[:-1], py[:-1], px[1:], py[1:]], 1)


def tracker(car_m, aid=1, sent=(), building=(), retry=None, swap=None, swap_required=()):
    """A road tracker's state as lane_pick reads it; car_m: the test's route of THIS pose (passed as car)."""
    return types.SimpleNamespace(aid=aid, car_m=dict(car_m), sent=set(sent), building=set(building),
                                 retry=dict(retry or {}), swap=swap, swap_required=set(swap_required))


def timed(path, v):
    """A path (k, 2) as lane_path makes it (k, 3): x, y, s to reach (its length at speed v)."""
    path = np.asarray(path, np.float64)
    if path.ndim == 2 and path.shape[1] >= 3:
        return path
    arc = np.concatenate([[0.0], np.cumsum(np.hypot(*(path[1:] - path[:-1]).T))])
    return np.column_stack([path, arc / max(v, 1e-9)])


NORTH = np.array([[0.0, 0.0], [0.0, 5000.0]])     # the predicted path: straight north


def r2_swap_busy(tr, anchor=None, conn=None):
    """r2's swap gate (406e0833b lane_pick): the tracker's swap only; for the r3 fail-first (Codex r304b P2)."""
    return getattr(tr, "swap", None) is not None or bool(getattr(tr, "swap_required", None))


def r3_swap_busy(tr, anchor=None, conn=None):
    """r3's swap_busy (e5c307f41): the union with any non-empty tr.redo and no probe term; for the r4 fail-first
    (Codex r304c P2: _built's ordinary short results fill redo)."""
    if anchor is not None and (getattr(anchor, "stale", None) or getattr(anchor, "swap_gate", None) is not None
                               or getattr(anchor, "stale_fresh", None)):
        return True
    if conn is not None and getattr(conn, "swap_token", None) is not None:
        return True
    return tr is not None and bool(getattr(tr, "swap", None) is not None or getattr(tr, "swap_required", None)
                                   or getattr(tr, "swap_sealed", False) or getattr(tr, "swap_error", None) is not None
                                   or getattr(tr, "redo", None))


def pick(tr, bridges, vy=30.0, vx=0.0, x=0.0, y=0.0, path=NORTH, guard=False, busy=False, now=100.0, aid=1,
         lane_aid=1, at=(0.0, 0.0), car=None, inflight=0):
    car = tr.car_m if car is None else car
    return deckspans.lane_pick(tr, aid, x, y, vx, vy, (lane_aid, at[0], at[1], bridges),
                               timed(path, math.hypot(vx, vy)), car, guard, busy, now, inflight)


class LanePickTest(unittest.TestCase):
    """deckspans.lane_pick: every state of the whole invariant (I3 / I4)."""

    def setUp(self):
        self.on = mock.patch.object(deckspans, "LANE_ON", True)
        self.on.start()
        self.addCleanup(self.on.stop)
        self.b = {(10, 1): segs_along(0, 400, 0, 460)}          # a bridge the car drives over, 400 m ahead
        self.tr = tracker({(10, 1): 400.0, (10, 2): 100.0})

    def test_a_bridge_ahead_on_the_path_is_promoted_and_planned(self):
        self.assertEqual(pick(self.tr, self.b), ((10, 1), [(10, 1)]))

    def test_off(self):
        """I4: the switch, a guard wait, the ground built, slow, no speed, no bridge, another anchor: nothing."""
        with mock.patch.object(deckspans, "LANE_ON", False):
            self.assertEqual(pick(self.tr, self.b), (None, []))
        self.assertEqual(pick(self.tr, self.b, guard=True), (None, []))
        self.assertEqual(pick(self.tr, self.b, busy=True), (None, []))
        self.assertEqual(pick(self.tr, self.b, vy=deckspans.LANE_MIN_V - 0.1), (None, []))
        self.assertEqual(pick(self.tr, self.b, vy=0.0), (None, []))      # (a pose without speed: vel (0, 0))
        self.assertEqual(pick(self.tr, {}), (None, []))
        self.assertEqual(pick(self.tr, self.b, lane_aid=2), (None, []))
        self.assertEqual(pick(tracker(self.tr.car_m, aid=2), self.b), (None, []))
        self.assertEqual(deckspans.lane_pick(self.tr, 1, 0, 0, 0, 30, None, timed(NORTH, 30.0), self.tr.car_m,
                                             False, False, 100.0), (None, []))

    def test_a_generation_swap_turns_it_off(self):
        """A swap running (tr.swap) or tiles a swap still requires: the lane names nothing (roads.GeoTracker.start adds
        every start of a local swap to swap_required, and the swap waits for every build)."""
        self.assertEqual(pick(tracker(self.tr.car_m, swap="tok"), self.b), (None, []))
        self.assertEqual(pick(tracker(self.tr.car_m, swap_required={(50, 50)}), self.b), (None, []))
        self.assertEqual(pick(tracker(self.tr.car_m, swap=None, swap_required=()), self.b)[0], (10, 1))

    def test_far_snapshot_or_no_route(self):
        """The snapshot made far from the car (a teleport, a long stall), or no route this pose: nothing."""
        self.assertEqual(pick(self.tr, self.b, at=(0.0, -deckspans.RADIUS_M - 1.0)), (None, []))
        self.assertEqual(pick(self.tr, self.b, car={}), (None, []))
        self.assertEqual(pick(self.tr, self.b, car=lambda: {}), (None, []))

    def test_the_route_is_this_poses_and_asked_only_past_the_cheap_gates(self):
        """car: THIS pose's route (only its tiles qualify, whatever the tracker's last car_m); a callable is asked once,
        and never when a cheap gate already says no."""
        last = tracker({(10, 1): 400.0})
        self.assertEqual(pick(last, self.b, car={(10, 2): 100.0}), (None, []), "not in this pose's route")
        calls = []

        def car():
            calls.append(1)
            return {(10, 1): 400.0}
        for kw in ({"guard": True}, {"busy": True}, {"vy": 1.0}, {"lane_aid": 2}):
            self.assertEqual(pick(self.tr, self.b, car=car, **kw), (None, []), kw)
        self.assertEqual(pick(tracker({}, swap="tok"), self.b, car=car), (None, []))
        self.assertEqual(calls, [])
        self.assertEqual(pick(tracker({}), self.b, car=car)[0], (10, 1))
        self.assertEqual(calls, [1])

    def test_an_overpass_the_car_drives_under_is_not_promoted(self):
        over = {(10, 1): segs_along(-60, 400, 60, 400)}         # across the path: under it
        self.assertEqual(pick(self.tr, over), (None, []))
        skew = {(10, 1): segs_along(-30, 380, 30, 440)}         # 45 degrees: |cos| 0.707, along enough
        self.assertEqual(pick(self.tr, skew)[0], (10, 1))
        steep = {(10, 1): segs_along(-40, 400, 40, 440)}        # |cos| 0.45: across
        self.assertEqual(pick(self.tr, steep), (None, []))

    def test_beside_or_behind_the_path_not(self):
        beside = {(10, 1): segs_along(deckspans.PATH_TOL_M + 5, 400, deckspans.PATH_TOL_M + 5, 460)}
        self.assertEqual(pick(self.tr, beside), (None, []))
        behind = {(10, 1): segs_along(0, -200, 0, -100)}
        tr = tracker({(10, 1): 150.0})
        path = np.array([[0.0, -500.0], [0.0, 5000.0]])         # (the tree's path from where the car was)
        self.assertEqual(pick(tr, behind, path=path), (None, []))
        self.assertEqual(pick(tr, behind, path=path, vy=-30.0)[0], (10, 1), "the same bridge ahead driving south")

    def test_reversed_heading(self):
        """Driving the other way: the bridge is behind; the heading line points away from it."""
        south = np.array([[0.0, 0.0], [0.0, -5000.0]])
        self.assertEqual(pick(self.tr, self.b, vy=-30.0, path=south), (None, []))

    def test_route_horizon_by_speed(self):
        """LANE_S of driving: a bridge 1200 m along the route at 100 mph (1341 m), not at 60 (805 m)."""
        b = {(10, 1): segs_along(0, 1200, 0, 1260)}
        tr = tracker({(10, 1): 1200.0})
        self.assertEqual(pick(tr, b, vy=60 * MPH), (None, []))
        self.assertEqual(pick(tr, b, vy=100 * MPH)[0], (10, 1))
        self.assertEqual(pick(tr, b, vy=200 * MPH)[0], (10, 1))
        self.assertEqual(pick(tracker({}), b, vy=200 * MPH), (None, []), "only tiles this pose's route wants (I2)")

    def test_a_bridge_far_along_the_path_on_a_near_tile_is_not_promoted(self):
        """Codex r304 P3: the cutoff is the bridge step's own time to reach along the path, not its tile's route
        distance. A winding path (a tree's, with its ETAs) meets the tile 450 m from the car (inside LANE_S x v = 900 m)
        but reaches the bridge on it only 39.5 s ahead: not promoted; the same bridge 29.5 s ahead: promoted. r1's rule
        (the tile's distance alone: no time column) promoted it."""
        v = 30.0
        b = {(10, 1): segs_along(300, 320, 300, 310, n=1)}      # (one step, its middle at (300, 315))
        tr = tracker({(10, 1): 450.0})
        far = np.array([[0.0, 0.0, 0.0], [0.0, 600.0, 20.0], [300.0, 600.0, 30.0], [300.0, 0.0, 50.0]])
        eta = 30.0 + (600.0 - 315.0) / 600.0 * 20.0
        self.assertAlmostEqual(eta, 39.5)
        self.assertEqual(pick(tr, b, vy=v, path=far), (None, []))
        near = far.copy()
        near[:, 2] *= 29.5 / 39.5
        self.assertEqual(pick(tr, b, vy=v, path=near), ((10, 1), [(10, 1)]))
        r1 = far.copy()
        r1[:, 2] = 0.0                                          # (r1: no time on the path, the route's distance only)
        self.assertEqual(pick(tr, b, vy=v, path=r1)[0], (10, 1), "the scenario is r1's defect")

    def test_sent_building_cooling(self):
        self.assertEqual(pick(tracker(self.tr.car_m, sent={(10, 1)}), self.b), (None, []))
        self.assertEqual(pick(tracker(self.tr.car_m, building={(10, 1)}), self.b), (None, [(10, 1)]))
        cool = tracker(self.tr.car_m, retry={(10, 1): 101.0})
        self.assertEqual(pick(cool, self.b, now=100.0), (None, [(10, 1)]), "never the guard's immediate retry")
        self.assertEqual(pick(cool, self.b, now=101.5)[0], (10, 1), "its cooldown over")

    def test_nearest_first_one_key_a_pose_and_the_cap(self):
        """Multiple bridges: the nearest by route (ties by key) alone; while LANE_MAX of the lane's own starts are in
        flight (LaneJobs), none; tiles the scheduler started on its own rank do not count."""
        b = {(10, 1): segs_along(0, 400, 0, 460), (10, 3): segs_along(0, 700, 0, 760),
             (10, 0): segs_along(0, 200, 0, 260), (11, 0): segs_along(0, 200, 0, 260)}
        car = {(10, 1): 400.0, (10, 3): 700.0, (10, 0): 200.0, (11, 0): 200.0}
        self.assertEqual(pick(tracker(car), b), ((10, 0), [(10, 0), (11, 0)]))
        self.assertEqual(pick(tracker(car, building={(10, 0)}), b)[0], (11, 0))
        self.assertEqual(pick(tracker(car, building={(10, 0), (11, 0)}), b), ((10, 1), [(10, 0), (11, 0)]))
        self.assertEqual(pick(tracker(car), b, inflight=deckspans.LANE_MAX - 1)[0], (10, 0))
        self.assertEqual(pick(tracker(car), b, inflight=deckspans.LANE_MAX), (None, [(10, 0), (11, 0)]))
        self.assertEqual(pick(tracker(car), b, inflight=deckspans.LANE_MAX + 1), (None, [(10, 0), (11, 0)]))

    def test_deterministic_whatever_the_dict_order(self):
        rng = np.random.default_rng(3)
        keys = [(int(a), int(b)) for a, b in rng.integers(0, 50, (12, 2))]
        b = {k: segs_along(0, 100 + 50 * i, 0, 140 + 50 * i) for i, k in enumerate(keys)}
        car = {k: 100.0 + 50 * (i % 3) for i, k in enumerate(keys)}
        want = pick(tracker(car), b)
        for _ in range(5):
            order = list(b)
            rng.shuffle(order)
            self.assertEqual(pick(tracker(car), {k: b[k] for k in order}, car={k: car[k] for k in order}), want)

    def test_path_test_equals_brute_force(self):
        """_on_path's leg box prefilter drops no leg that a step is within PATH_TOL_M of, and its time is the one at
        the step's foot on its nearest leg (random steps and timed paths, about half of them past LANE_S)."""
        rng = np.random.default_rng(7)

        def brute(segs, path):
            for s in segs:
                m = (s[:2] + s[2:]) / 2
                d = s[2:] - s[:2]
                best = None
                for a, b in zip(path[:-1], path[1:]):
                    ab = b[:2] - a[:2]
                    L2 = float(ab @ ab)
                    if L2 <= 1e-12:
                        continue
                    t = min(1.0, max(0.0, float((m - a[:2]) @ ab) / L2))
                    dist = float(np.hypot(*(a[:2] + t * ab - m)))
                    if best is None or dist < best[0]:
                        best = (dist, ab, a[2] + t * (b[2] - a[2]))
                if best and best[0] <= deckspans.PATH_TOL_M and best[2] <= deckspans.LANE_S and \
                        abs(float(d @ best[1])) / (np.hypot(*d) * np.hypot(*best[1])) >= deckspans.PATH_ALIGN:
                    return True
            return False
        hits = {True: 0, False: 0}
        for _ in range(600):
            n = int(rng.integers(2, 12))
            xy = np.cumsum(rng.uniform(-40, 40, (n, 2)), 0)
            path = np.column_stack([xy, np.cumsum(rng.uniform(0.0, 9.0, n))])
            segs = rng.uniform(-150, 150, (int(rng.integers(1, 6)), 4))
            got = deckspans._on_path(segs, path)
            self.assertEqual(got, brute(segs, path))
            hits[got] += 1
        self.assertGreater(min(hits.values()), 30, hits)

    def test_at_most_lane_tests_tiles_tested(self):
        b = {(10, i): segs_along(-60, 100 + 10 * i, 60, 100 + 10 * i) for i in range(deckspans.LANE_TESTS)}
        b[(11, 0)] = segs_along(0, 400, 0, 460)                 # (on the path, behind LANE_TESTS overpass tiles)
        car = {k: 100.0 + i for i, k in enumerate(sorted(b))}
        car[(11, 0)] = 400.0
        self.assertEqual(pick(tracker(car), b), (None, []))
        self.assertEqual(pick(tracker(car, sent={(10, 0)}), b)[0], (11, 0), "tested once a nearer one is sent")

    def test_lane_path(self):
        """(k, 3): x, y, s to reach: the heading line timed at the car's speed; a tree's mpp (its own ETAs) as it is;
        a tree with only a line, timed by its length at the car's speed; a short or empty tree: the heading line."""
        p = deckspans.lane_path(None, 1.0, 2.0, 0.0, 10.0, 300.0)
        self.assertEqual(p.tolist(), [[1.0, 2.0, 0.0], [1.0, 302.0, 30.0]])
        self.assertEqual(deckspans.lane_path(None, 0.0, 0.0, 0.0, 0.0, 0.0).shape, (0, 3))
        mpp = np.array([[0.0, 0.0, 0.0], [5.0, 50.0, 4.0], [9.0, 99.0, 9.5]])
        tree = types.SimpleNamespace(mpp=mpp, mpp_xy=lambda: mpp[:, :2])
        self.assertEqual(deckspans.lane_path(tree, 0.0, 0.0, 0.0, 10.0, 300.0).tolist(), mpp.tolist())
        line = types.SimpleNamespace(mpp_xy=lambda: np.array([[0.0, 0.0], [0.0, 50.0], [0.0, 150.0]]))
        self.assertEqual(deckspans.lane_path(line, 0.0, 0.0, 0.0, 10.0, 300.0).tolist(),
                         [[0.0, 0.0, 0.0], [0.0, 50.0, 5.0], [0.0, 150.0, 15.0]])
        heading = [[0.0, 0.0, 0.0], [0.0, 300.0, 30.0]]
        for short in (np.zeros((1, 3)), np.zeros((0, 3))):
            got = deckspans.lane_path(types.SimpleNamespace(mpp=short), 0.0, 0.0, 0.0, 10.0, 300.0)
            self.assertEqual(got.tolist(), heading, len(short))


class LaneJobsTest(unittest.TestCase):
    """deckspans.LaneJobs: the lane's starts counted until the tracker retires them, whatever the snapshot holds."""

    def test_held_while_building_retired_after(self):
        j = deckspans.LaneJobs()
        tr = types.SimpleNamespace(aid=1, building=set())
        self.assertEqual(j.inflight(tr), 0)
        j.named((1, 1))
        tr.building = {(1, 1), (5, 5)}
        self.assertEqual(j.inflight(tr), 1)
        j.named((2, 2))                         # (named, not started: the slots were full)
        self.assertEqual(j.inflight(tr), 1, "a named key the tracker did not start leaves at the next pose")
        tr.building = {(1, 1), (2, 2), (5, 5)}  # (started later on the scheduler's own rank: not the lane's)
        self.assertEqual(j.inflight(tr), 1)
        tr.building = {(2, 2), (5, 5)}
        self.assertEqual(j.inflight(tr), 0, "retired when its build ends")

    def test_a_new_anchor_resets(self):
        j = deckspans.LaneJobs()
        tr = types.SimpleNamespace(aid=1, building={(1, 1)})
        j.inflight(tr)
        j.named((1, 1))
        self.assertEqual(j.inflight(tr), 1)
        tr.aid = 2                              # (GeoTracker.on_pose's new building set comes after: still holds it)
        self.assertEqual(j.inflight(tr), 0)


def bridge_feats(bridges, length=8000.0):
    """A road north from (0, 0) with the given bridge pieces (y0, y1) on it."""
    flags = [(0, "is_bridge", y0 / length, y1 / length) for y0, y1 in bridges]
    return features([[(0.0, 0.0), (0.0, length)]], ["primary"], flags=flags)


class FakeMapdata:
    def __init__(self, feats):
        self.feats, self.reads = feats, 0

    def has(self, key, layer):
        return layer == "roads"

    def layer_unkept(self, key, layer, kind="background"):
        self.reads += 1
        return self.feats


class BridgeTilesTest(unittest.TestCase):
    def test_steps_listed_by_the_tile_they_are_in(self):
        pieces = [("a", np.array([[0.0, 0.0], [0.0, 700.0], [100.0, 900.0]]))]
        got = deckspans.bridge_tiles(FRAME, pieces)
        steps = np.concatenate(list(got.values()), 0)
        L = np.hypot(steps[:, 2] - steps[:, 0], steps[:, 3] - steps[:, 1])
        self.assertLessEqual(float(L.max()), deckspans.LANE_STEP_M + 1e-9)
        self.assertAlmostEqual(float(L.sum()), 700.0 + math.hypot(100.0, 200.0), 6)
        for k, s in got.items():
            mid = np.zeros((len(s), 3))
            mid[:, 0], mid[:, 1] = (s[:, 0] + s[:, 2]) / 2, (s[:, 1] + s[:, 3]) / 2
            lla = geotiles.world_to_geodetic(FRAME, mid)
            gx, gy = geotiles.tile_of(lla[0], lla[1])
            self.assertTrue((gx == k[0]).all() and (gy == k[1]).all())
        self.assertGreaterEqual(len(got), 3)                      # (~900 m at z17's ~236 m tiles here)
        self.assertEqual(deckspans.bridge_tiles(FRAME, []), {})

    def test_snapshot_and_the_message_unchanged(self):
        """Spans.make publishes the lane snapshot (aid, x, y, {tile: steps}) whole; the message is the same bytes with
        the lane on or off; a new anchor resets it."""
        f = bridge_feats([(400.0, 460.0)])
        msgs = {}
        for on in (False, True):
            with mock.patch.object(deckspans, "LANE_ON", on):
                s = deckspans.Spans(FakeMapdata(f))
                msgs[on] = s.make(1, FRAME, 0.0, 0.0)
                if not on:
                    self.assertIsNone(s.lane)
                    continue
                aid, x, y, tiles = s.lane
                self.assertEqual((aid, x, y), (1, 0.0, 0.0))
                want = deckspans.bridge_tiles(FRAME, deckspans.cell_pieces(f, FRAME))
                self.assertEqual(set(tiles), set(want))
                snap = s.lane
                s.make(1, FRAME, 10.0, 0.0)                         # (not sent again: still a fresh snapshot)
                self.assertIsNot(s.lane, snap)
                self.assertEqual(set(snap[3]), set(want), "the old snapshot never changed in place")
                s.make(2, FRAME, 10.0, 0.0)
                self.assertEqual(s.lane[0], 2)
        self.assertEqual(msgs[False], msgs[True])


class TrackerHarness:
    """A real roads.GeoTracker driven by the native scheduler (road_geo) with fake builds: each started tile takes
    build_s (s, or a function of the key), BUILD_PER_POSE at once; poses at 2 Hz; the lane as Connection.bridge_lane
    runs it: this pose's route (roads.geo_wanted on the same frame, position and velocity road_geo gets; no reach tree
    here), LaneJobs, the Spans snapshot remade every MOVE_M from the bridge steps within RADIUS_M + CELL_MARGIN_M of
    the car (the cells read). old_rule: r1's lane (the last pose's tr.car_m, the cap = building tiles in the
    snapshot, no swap gate, the path without times), for fail-first evidence. swap(now) -> 'begin' / 'end' / None: a
    local generation swap (GeoTracker.swap_begin(local=True) / swap_end(True)) before that pose; 'gate': stale_swap's
    terrain staging first (the anchor stale and its swap_gate set, the tracker untouched; 'begin' then clears stale as
    the barrier does, 'end' the gate). r2_rule: the lane's swap gate as r2 had it (the tracker's swap state only).
    complete(key, n) -> bool: each build's result goes through the real GeoTracker._built (its n-th build of key; a
    content and a skin, the content marked complete or short), the tracker's clock (time.monotonic in _built's retry
    deadlines) the harness's; without it a build's end only marks the tile sent and skinned. swap_rule: the lane's
    swap predicate in place of deckspans.swap_busy (an older round's, for fail-first evidence)."""

    def __init__(self, bridges, lane, v, build_s=2.5, guard=None, busy=None, old_rule=False, length=8000.0,
                 swap=None, r2_rule=False, complete=None, swap_rule=None):
        self.t = roads.GeoTracker()
        self.r2_rule = r2_rule      # (r2's swap gate: tr.swap / swap_required only, Codex r304b)
        self.swap_rule = r2_swap_busy if r2_rule else swap_rule
        self.complete, self.futs, self.builds = complete, {}, {}
        self.redo_idle = []         # (time, tr.redo) of the poses whose tracker had redo with no swap at all
        self.anchor = types.SimpleNamespace(stale=(), swap_gate=None, stale_fresh=set())
        self.begin_due = None       # s the last build running at swap_begin still had to go
        self.begin_required = None  # swap_required just after swap_begin
        self.t.pool = object()
        self.lane_on, self.v, self.build_s, self.old_rule = lane, v, build_s, old_rule
        self.guard, self.busy = guard or (lambda now: None), busy or (lambda now: False)
        self.swap = swap or (lambda now: None)
        f = bridge_feats(bridges, length)
        self.all = deckspans.bridge_tiles(FRAME, deckspans.cell_pieces(f, FRAME))
        self.snap, self.snap_y = None, None
        self.jobs = deckspans.LaneJobs()
        self.now, self.done = 0.0, {}
        self.starts = []            # (time, key, y of the car)
        self.promoted = []          # (time, key, this pose's car set after road_geo, swap running at the lane)
        self.lane_started = set()   # (lane jobs in flight: named and started that pose, until their build ends)
        self.max_lane_slots = 0
        self.evicted_running = 0    # poses with a lane job in flight whose tile the snapshot no longer has
        self.wanted_each = []       # (keys wanted by the pose, deck_first, started) per pose
        self.required_each = []     # (swap running, swap_required after the pose, keys started) per pose
        self.conn = types.SimpleNamespace(s=None, send=lambda m: None, road_patch=True)
        h = self

        class Loop:
            def now(self):
                return h.now

            def run_in_executor(self, _pool, _build, aid, gx, gy, content, skin, make):
                h.starts.append((h.now, (gx, gy), h.y))
                h.done[(gx, gy)] = h.now + (h.build_s((gx, gy)) if callable(h.build_s) else h.build_s)
                fut = h.futs[(gx, gy)] = Future()
                return fut

        self.loop = Loop()

    def snapshot(self, y):
        r = deckspans.RADIUS_M + deckspans.CELL_MARGIN_M
        out = {}
        for k, s in self.all.items():
            mx, my = (s[:, 0] + s[:, 2]) / 2, (s[:, 1] + s[:, 3]) / 2
            m = np.hypot(mx, my - y) <= r
            if m.any():
                out[k] = s[m]
        return (1, 0.0, y, out)

    def pose(self, y, v=None):
        t, now = self.t, self.now
        v = self.v if v is None else v
        self.y = y
        for k, at in list(self.done.items()):
            if at <= now:
                del self.done[k]
                fut = self.futs.pop(k)
                if self.complete is not None:
                    n = self.builds[k] = self.builds.get(k, 0) + 1
                    name = f"{k[0]}_{k[1]}"
                    res = {"content": (f"/roads/{name}.json", 1, {"h": name, "complete": bool(self.complete(k, n))}),
                           "skin": (f"/roads/{name}_s.json", {"h": "s" + name})}
                    with mock.patch.object(roads.time, "monotonic", lambda: self.now):
                        fut.set_result(res)     # (the tracker's done callback: the real _built)
                else:
                    t.building.discard(k)
                    t.futs.pop(k, None)
                    t.sent.add(k)
                    t.skins.add(k)      # (content and skin in: GeoTracker._built's whole result)
                self.lane_started.discard(k)
        sw = self.swap(now)
        if sw == "gate":
            self.anchor.stale, self.anchor.swap_gate = ("gen",), object()
        elif sw == "begin":
            self.anchor.stale = ()
            self.begin_due = max((self.done[k] - now for k in t.building), default=0.0)
            t.swap_begin(("tok", now), local=True)
            self.begin_required = set(t.swap_required)
        elif sw == "end":
            t.swap_end(True)
            self.anchor.swap_gate = None
        if self.snap_y is None or abs(y - self.snap_y) >= deckspans.MOVE_M:
            self.snap, self.snap_y = self.snapshot(y), y
        msg = {}
        g = self.guard(now)
        if g is not None:
            msg["deckWait"] = [geotiles.key(*g)]
        swapping = deckspans.swap_busy(t, self.anchor)
        if t.redo and t.swap is None and not t.swap_required and not t.swap_sealed:
            self.redo_idle.append((now, set(t.redo)))
        r2 = (mock.patch.object(deckspans, "swap_busy", self.swap_rule) if self.swap_rule is not None
              else contextlib.nullcontext())
        with mock.patch.object(deckspans, "LANE_ON", self.lane_on), r2:
            guard = bool(deckspans.wait_keys(msg.get("deckWait")))
            path = deckspans.lane_path(None, 0.0, y, 0.0, v, deckspans.LANE_S * v)
            if self.old_rule:           # (r1: the last pose's route, the snapshot's cap, no swap gate, no times)
                view = types.SimpleNamespace(aid=t.aid, sent=t.sent, building=t.building, retry=t.retry)
                car = dict(getattr(t, "car_m", None) or {})
                inflight = len(t.building & set(self.snap[3]))
                path = np.column_stack([path[:, :2], np.zeros(len(path))])
            else:
                view = t
                car = lambda: roads.geo_wanted(FRAME, 0.0, y, 0.0, v, None)     # noqa: E731
                inflight = self.jobs.inflight(t)
            key, _plan = deckspans.lane_pick(view, 1, 0.0, y, 0.0, v, self.snap, path, car, guard, self.busy(now), now,
                                             inflight, anchor=None if self.old_rule else self.anchor)
        if key is not None:
            msg["deckWait"] = [geotiles.key(*key)]
            self.jobs.named(key)
        t.deck_first = deckspans.wait_keys(msg.get("deckWait"))       # (host/trackers/pose.rs)
        n0 = len(self.starts)
        t.on_pose(self.conn, 1, 0.0, y, self.loop, None, vel=(0.0, v), frame=FRAME, ground_busy=self.busy(now))
        new = [k for _t, k, _y in self.starts[n0:]]
        if key is not None:
            self.promoted.append((now, key, set(t.car), swapping))
            if key in new:
                self.lane_started.add(key)
        running = t.building & self.lane_started
        self.max_lane_slots = max(self.max_lane_slots, len(running))
        if running - set(self.snap[3]):
            self.evicted_running += 1
        wanted = {k for k, at in (t.__dict__.get("wanted_at") or {}).items() if at == now}
        self.wanted_each.append((wanted, set(t.deck_first), new))
        self.required_each.append((t.swap is not None, set(t.swap_required), new))
        return key, new

    def drive(self, y0, y1):
        y = y0
        while y <= y1:
            self.pose(y)
            self.now += 0.5
            y += self.v * 0.5
        return self

    def first_start(self, keys):
        got = [(tm, y) for tm, k, y in self.starts if k in keys]
        return min(got) if got else None


class SchedulerTest(unittest.TestCase):
    """The real tracker and native scheduler: the bridge tile starts before older queued tiles; the lane never takes
    more than LANE_MAX slots, never starts a tile this pose did not want, and the tile under the car still starts."""

    BRIDGE = (1500.0, 1560.0)

    def bridge_keys(self, h):
        return set(h.all)

    def test_the_bridge_tile_first_with_the_lane_not_without(self):
        v = 100 * MPH
        lead = {}
        for lane in (False, True):
            h = TrackerHarness([self.BRIDGE], lane, v, build_s=4.0).drive(0.0, 1400.0)
            got = h.first_start(self.bridge_keys(h))
            self.assertIsNotNone(got, f"lane={lane}: bridge tile started before the car got there")
            lead[lane] = (self.BRIDGE[0] - got[1]) / v           # s of driving left when it started
            if lane:
                self.assertTrue(h.promoted)
                self.assertLessEqual(h.max_lane_slots, deckspans.LANE_MAX)
                # older queued tiles: wanted (and not started) before the bridge tile started, started after it
                t_b = got[0]
                later = {k for tm, k, _y in h.starts if tm > t_b}
                older = set()
                for (wanted, _deck, new), i in zip(h.wanted_each, range(int(t_b / 0.5))):
                    older |= wanted
                self.assertTrue(older & later, "some tile queued before the bridge's started after it")
        self.assertGreater(lead[True], lead[False] + 3.0, lead)

    def test_speed_tiers(self):
        """60 / 100 / 200 mph: the bridge's tile starts with about LANE_S of driving left (at 200 mph about as far
        as the cells read: ~18 s), never later than without the lane."""
        for mph in (60, 100, 200):
            v = mph * MPH
            bridge = (3000.0, 3060.0)
            res = {}
            for lane in (False, True):
                h = TrackerHarness([bridge], lane, v, build_s=4.0).drive(0.0, 2990.0)
                got = h.first_start(set(h.all))
                res[lane] = None if got is None else (bridge[0] - got[1]) / v
                if lane:
                    self.assertLessEqual(h.max_lane_slots, deckspans.LANE_MAX)
            self.assertIsNotNone(res[True], mph)
            want = min(deckspans.LANE_S, (deckspans.RADIUS_M + deckspans.CELL_MARGIN_M) / v) - 3.0
            self.assertGreaterEqual(res[True], want, (mph, res))
            self.assertGreaterEqual(res[True], res[False] or 0.0, (mph, res))

    def test_no_tile_this_pose_did_not_want_and_the_car_tile_still_starts(self):
        """I2 / I3 on a drive over several bridges (a long one across tiles): every started tile was wanted by its own
        pose (no guard here: the lane's deck_first adds nothing); every lane key is in this pose's route; at most
        LANE_MAX lane slots; the tile under the car starts every time a pose has it unbuilt and a slot free."""
        v = 100 * MPH
        h = TrackerHarness([(900.0, 960.0), (1500.0, 2300.0), (3100.0, 3140.0)], True, v, build_s=6.0)
        h.drive(0.0, 3000.0)
        self.assertGreaterEqual(len(h.promoted), 3)
        self.assertLessEqual(h.max_lane_slots, deckspans.LANE_MAX)
        for wanted, deck, new in h.wanted_each:
            self.assertLessEqual(deck, wanted, "the lane's deck_first is in this pose's wanted set")
            for k in new:
                self.assertIn(k, wanted)
        for _now, key, cur_car, _swap in h.promoted:
            self.assertIn(key, cur_car, "a lane key is a tile this pose's route wants")
        self.assertEqual(len({k for _t, k, _y in h.starts}), len(h.starts), "no tile started twice")
        under = {geotiles.tiles_near(FRAME, 0.0, y, 1.0, exact=True)[0][:2] for y in range(0, 3000, 200)}
        started = {k for _t, k, _y in h.starts}
        self.assertTrue(under <= started, under - started)

    def test_a_guard_wait_or_ground_work_leaves_the_order_alone(self):
        """While the mod's guard waits on a tile its keys alone are deck_first; while the ground is built the lane is
        off: the starts equal a run without the lane."""
        v = 100 * MPH
        gk = geotiles.tiles_near(FRAME, 0.0, 700.0, 1.0, exact=True)[0][:2]
        for kw in ({"guard": lambda now: gk}, {"busy": lambda now: True}):
            runs = [TrackerHarness([self.BRIDGE], lane, v, build_s=4.0, **kw).drive(0.0, 1400.0) for lane in (False, True)]
            self.assertEqual([k for _t, k, _y in runs[0].starts], [k for _t, k, _y in runs[1].starts], kw)
            self.assertEqual(runs[1].promoted, [])

    def test_no_bridge_near_is_today(self):
        v = 100 * MPH
        runs = [TrackerHarness([(7000.0, 7040.0)], lane, v).drive(0.0, 1200.0) for lane in (False, True)]
        self.assertEqual(runs[0].starts, runs[1].starts)
        self.assertEqual(runs[1].promoted, [])


class OwnershipRuleTest(unittest.TestCase):
    """Codex r304's replays of the native scheduler (both P2s), each run with r1's rule first (it must break there)
    and with the rule now."""

    SLOW = (700.0, 740.0)       # a bridge whose tile the corridor wants at 25.1 m/s and only the disc at 24.99 does not

    def slowdown(self, old_rule, swap=False):
        """Two poses: 25.1 m/s at y=0 (the mod's guard waits on the tile under the car: the lane is off, and the
        bridge's tile, ~640 m ahead, is not among the nearest four started), then 24.99 m/s (below roads.FAST_MS: the
        route is the SEND_M disc alone) 0.5 s later with the guard done; builds of 0.4 s, so the slots are free again.
        swap: a local generation swap begins before the second pose."""
        under = geotiles.tiles_near(FRAME, 0.0, 0.0, 1.0, exact=True)[0][:2]
        h = TrackerHarness([self.SLOW], True, 25.1, build_s=0.4, old_rule=old_rule,
                           guard=lambda now: under if now < 0.25 else None,
                           swap=(lambda now: "begin" if swap and 0.25 < now < 0.75 else None))
        h.pose(0.0, 25.1)
        h.now = 0.5
        bkeys = set(h.all)
        first_car = set(h.t.car)
        h.pose(25.1 * 0.5, 24.99)
        second_car = set(h.t.car)
        self.assertTrue(bkeys & first_car, "precondition: the 25.1 m/s route wants the bridge's tile")
        self.assertFalse(bkeys & second_car, "precondition: the 24.99 m/s route does not")
        self.assertFalse(bkeys & {k for _t, k, _y in h.starts if _t == 0.0}, "precondition: not started at pose 1")
        return h, bkeys

    def test_slowing_below_fast_ms_starts_nothing_extra(self):
        """25.1 -> 24.99 m/s (Codex r304 P2 #2): the bridge's tile left this pose's route; the lane must not name it
        (r1 named it from the last pose's route and the deck_first union started a tile no rule of this pose wanted)."""
        h, bkeys = self.slowdown(old_rule=True)
        started = {k for _t, k, _y in h.starts if _t == 0.5}
        self.assertTrue(bkeys & started, "fail-first: r1's rule starts the bridge tile")
        wanted, _deck, new = h.wanted_each[-1]
        self.assertTrue(set(new) - wanted, "fail-first: r1 starts a tile this pose did not want")
        h, bkeys = self.slowdown(old_rule=False)
        started = {k for _t, k, _y in h.starts if _t == 0.5}
        self.assertFalse(bkeys & started)
        self.assertEqual(h.promoted, [])
        for wanted, deck, new in h.wanted_each[1:]:
            self.assertEqual(deck, set())
            self.assertLessEqual(set(new), wanted)

    def test_a_local_swap_is_never_extended_by_the_lane(self):
        """The same slowdown with a local generation swap begun before the second pose (Codex r304 P2 #2): r1's lane
        tile entered swap_required (the swap then waits for its build); now the lane names nothing while a swap runs,
        so swap_required holds only what the swap began with and tiles this pose wanted."""
        h, bkeys = self.slowdown(old_rule=True, swap=True)
        self.assertTrue(bkeys & h.t.swap_required, "fail-first: r1's lane tile is in swap_required")
        h, bkeys = self.slowdown(old_rule=False, swap=True)
        self.assertFalse(bkeys & h.t.swap_required)
        self.assertEqual(h.promoted, [])

    def test_off_during_a_long_local_swap_and_back_after(self):
        """A drive at 100 mph over bridges with a local swap running from 4 s to 12 s: no lane key while the swap runs
        or still requires tiles; every tile that entered swap_required during it was wanted by its pose (the lane's
        deck_first added none); the lane promotes again once the swap is over; at most LANE_MAX lane jobs."""
        v = 100 * MPH
        bridges = [(y, y + 40.0) for y in range(700, 6000, 450)]
        sw = {8: "begin", 24: "end"}
        h = TrackerHarness(bridges, True, v, build_s=3.0, length=8000.0,
                           swap=lambda now: sw.get(int(round(now * 2))))
        h.drive(0.0, 4500.0)
        self.assertTrue(any(s for s, _r, _n in h.required_each), "the swap ran")
        for _now, _key, _car, swapping in h.promoted:
            self.assertFalse(swapping, "no lane key while a swap runs")
        self.assertTrue([p for p in h.promoted if p[0] < 4.0], "promoted before the swap")
        self.assertTrue([p for p in h.promoted if p[0] > 12.0], "promoted again after it")
        before = set()
        for (wanted, deck, new), (swapping, req, _n) in zip(h.wanted_each, h.required_each):
            if swapping:
                self.assertEqual(deck, set(), "the lane names nothing during the swap")
                self.assertLessEqual(set(new), wanted)
                self.assertLessEqual(req - before, wanted | before)
            before = req
        self.assertLessEqual(h.max_lane_slots, deckspans.LANE_MAX)

    def test_200_mph_long_builds_never_more_than_lane_max_in_flight(self):
        """200 mph, builds of 40-50 s (by tile: the slots free at different times), a bridge every ~400 m (Codex r304
        P2 #1): lane jobs still build long after their cells left the Spans snapshot; r1 counted the cap from the
        snapshot and a third (and more) lane start took a slot; LaneJobs counts them until the tracker retires them:
        never more than LANE_MAX in flight."""
        v = 200 * MPH
        bridges = [(y, y + 40.0) for y in range(500, 11500, 400)]
        runs = {}
        for old in (True, False):
            h = TrackerHarness(bridges, True, v, build_s=lambda k: 40.0 + (k[0] * 7 + k[1] * 13) % 11, old_rule=old,
                               length=12000.0)
            h.drive(0.0, 10000.0)
            runs[old] = h
        self.assertGreater(runs[True].max_lane_slots, deckspans.LANE_MAX, "fail-first: r1 exceeds the cap")
        h = runs[False]
        self.assertGreater(h.evicted_running, 0, "lane jobs ran on outside the snapshot (the case is exercised)")
        self.assertLessEqual(h.max_lane_slots, deckspans.LANE_MAX)
        self.assertGreaterEqual(len({k for _t, k, _c, _s in h.promoted}), 3)
        for _now, key, cur_car, _swap in h.promoted:
            self.assertIn(key, cur_car)


class ConnectionLaneTest(unittest.TestCase):
    """earthd Connection.bridge_lane: deckWait written only when the guard waits on nothing; every gate off; the
    route asked of roads.geo_wanted with road_geo's own arguments; LaneJobs kept on the connection."""

    def conn(self, **kw):
        import earthd
        tr = tracker({}, aid=1)
        tr.geo = True
        tr.clock = lambda: 100.0
        d = types.SimpleNamespace(lane=(1, 0.0, 0.0, {(10, 1): segs_along(0, 400, 0, 460)}), stats={})
        c = types.SimpleNamespace(deck_guard=True, active=1, following=True, map_view=False, map_open=False,
                                  teleport_pending=False, decks=d, roads=tr, focus=(0.0, 0.0), vel=(0.0, 30.0),
                                  terrain_wait=0,
                                  s=types.SimpleNamespace(mapdata=object(),
                                                          anchors={1: types.SimpleNamespace(frame=FRAME)}))
        for k, v in kw.items():
            setattr(c, k, v)
        return c, earthd.Connection.bridge_lane

    def run_lane(self, msg, tree=None, route=None, calls=None, c=None, **kw):
        import earthd
        if c is None:
            c, _f = self.conn(**kw)
        c._lane_msg = msg
        route = {(10, 1): 400.0} if route is None else route

        def geo_wanted(frame, x, y, vx=0.0, vy=0.0, tree=None):
            if calls is not None:
                calls.append((frame, x, y, vx, vy, tree))
            return dict(route)
        with mock.patch.object(deckspans, "LANE_ON", True), mock.patch.object(roads, "geo_wanted", geo_wanted):
            got = earthd.Connection.bridge_lane(c, 1, tree)
        self.assertFalse(hasattr(c, "_lane_msg"), "the stash cleared")
        return got

    def test_written_when_the_guard_waits_on_nothing(self):
        for empty in (None, [], {}):
            msg = {"type": "pose", "x": 1.0} if empty is None else {"type": "pose", "x": 1.0, "deckWait": empty}
            cells = self.run_lane(msg)
            self.assertEqual(msg["deckWait"], [geotiles.key(10, 1)])
            self.assertEqual(msg["type"], "pose")
            self.assertEqual(msg["x"], 1.0)
            self.assertEqual(cells, [geotiles.tile_cell(10, 1)])

    def test_the_route_is_road_geos_own(self):
        """geo_wanted(frame of the anchor, focus, vel, tree), the tree dropped below reach.MIN_V as road_geo drops it;
        a tile not in that route is not named."""
        import reach
        tree = types.SimpleNamespace(mpp=np.array([[0.0, 0.0, 0.0], [0.0, 900.0, 30.0]]))
        calls = []
        self.run_lane({}, tree=tree, calls=calls)
        self.assertEqual(calls, [(FRAME, 0.0, 0.0, 0.0, 30.0, tree)])
        calls = []
        with mock.patch.object(reach, "MIN_V", 31.0):
            self.run_lane({}, tree=tree, calls=calls)
        self.assertEqual(calls, [(FRAME, 0.0, 0.0, 0.0, 30.0, None)])
        msg = {}
        self.assertIsNone(self.run_lane(msg, route={(10, 2): 100.0}))
        self.assertEqual(msg, {})

    def test_lane_jobs_kept_and_capped(self):
        """The named key is counted on the connection's LaneJobs while the tracker builds it; at LANE_MAX in flight
        the lane names nothing more; once they are retired it names again."""
        c, _f = self.conn()
        msg = {}
        self.run_lane(msg, c=c)
        self.assertEqual(msg["deckWait"], [geotiles.key(10, 1)])
        self.assertEqual(c.lane_jobs.keys, {(10, 1)})
        c.roads.building = {(10, 1), (10, 7)}       # (both started: the lane's (10, 1) and an earlier lane key)
        c.lane_jobs.named((10, 7))
        c.decks.lane[3][(10, 3)] = segs_along(0, 600, 0, 660)
        route = {(10, 1): 400.0, (10, 3): 600.0}
        msg = {}
        self.assertEqual(self.run_lane(msg, c=c, route=route),
                         [geotiles.tile_cell(10, 1), geotiles.tile_cell(10, 3)])
        self.assertEqual(msg, {}, "LANE_MAX lane jobs in flight: nothing named")
        c.roads.building = set()
        msg = {}
        self.run_lane(msg, c=c, route=route)
        self.assertEqual(msg["deckWait"], [geotiles.key(10, 1)], "retired: the lane names again")

    def test_the_guard_keys_kept(self):
        k = geotiles.key(5, 5)
        msg = {"deckWait": [k]}
        self.assertEqual(self.run_lane(msg), None)
        self.assertEqual(msg, {"deckWait": [k]})

    def test_every_gate_leaves_the_message(self):
        swapping = tracker({}, aid=1, swap="tok")
        swapping.geo = True
        required = tracker({}, aid=1, swap_required={(3, 3)})
        required.geo = True
        gates = [{"deck_guard": False}, {"active": 2}, {"following": False}, {"map_view": True}, {"map_open": True},
                 {"teleport_pending": True}, {"terrain_wait": 1}, {"vel": (0.0, 0.0)}, {"decks": None},
                 {"roads": types.SimpleNamespace(geo=False)}, {"s": types.SimpleNamespace(mapdata=None)},
                 {"roads": swapping}, {"roads": required}]
        for g in gates:
            msg = {"type": "pose"}
            self.run_lane(msg, **g)
            self.assertEqual(msg, {"type": "pose"}, g)
        msg = {"type": "pose"}
        c, f = self.conn()
        c._lane_msg = msg
        with mock.patch.object(deckspans, "LANE_ON", False):
            self.assertIsNone(f(c, 1, None))
        self.assertEqual(msg, {"type": "pose"})
        c, f = self.conn()
        self.assertIsNone(f(c, 1, None), "no stashed message (a pose that did not reach _pose_ground)")

    def test_the_tree_path_rejects_a_bridge_off_it(self):
        """The reach tree's most probable path turns off before the bridge: not promoted."""
        tree = types.SimpleNamespace(mpp=np.array([[0.0, 0.0, 0.0], [0.0, 200.0, 7.0], [600.0, 300.0, 27.0]]))
        msg = {}
        self.assertIsNone(self.run_lane(msg, tree=tree))
        self.assertEqual(msg, {})

    def test_the_tree_path_too_late_rejects_it(self):
        """The tree's path reaches the bridge 39.5 s ahead (its own ETAs), though the tile is 400 m along the route:
        not promoted; 29.5 s: promoted."""
        for eta, want in ((39.5, None), (29.5, [geotiles.tile_cell(10, 1)])):
            tree = types.SimpleNamespace(mpp=np.array([[0.0, 0.0, 0.0], [0.0, 400.0, eta], [0.0, 900.0, eta + 15]]))
            msg = {}
            self.assertEqual(self.run_lane(msg, tree=tree), want, eta)

    def test_kill_switch_read_at_import(self):
        import subprocess
        here = Path(__file__).resolve().parents[1]
        for env, want in (("0", "False"), ("1", "True"), ("", "True")):
            out = subprocess.run([sys.executable, "-c", "import deckspans; print(deckspans.LANE_ON)"], cwd=here,
                                 env={"BNGE_BRIDGE_LANE": env, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), want, out.stderr[-400:])


class SwapBusyTest(unittest.TestCase):
    """deckspans.swap_busy, the lane's one swap predicate (Codex r304b P2): each swap / stale state alone turns the lane
    off; idle (and only history left from a past swap) leaves it on."""

    def setUp(self):
        self.on = mock.patch.object(deckspans, "LANE_ON", True)
        self.on.start()
        self.addCleanup(self.on.stop)
        self.b = {(10, 1): segs_along(0, 400, 0, 460)}

    @staticmethod
    def idle():
        tr = tracker({(10, 1): 400.0})
        tr.swap_sealed, tr.swap_error, tr.redo = False, None, set()
        anchor = types.SimpleNamespace(stale=(), swap_gate=None, stale_fresh=set(), stale_held=False, stale_why=None,
                                       stale_terminal=None, stale_missing=set(), stale_fut=None, stale_closed=False)
        return tr, anchor, types.SimpleNamespace(swap_token=None, swap_done=None)

    def lane(self, tr, anchor, conn):
        return deckspans.lane_pick(tr, 1, 0.0, 0.0, 0.0, 30.0, (1, 0.0, 0.0, self.b), timed(NORTH, 30.0), tr.car_m,
                                   False, False, 100.0, 0, anchor=anchor, conn=conn)

    def test_idle_promotes(self):
        tr, anchor, conn = self.idle()
        self.assertFalse(deckspans.swap_busy(tr, anchor, conn))
        self.assertEqual(self.lane(tr, anchor, conn), ((10, 1), [(10, 1)]))
        self.assertFalse(deckspans.swap_busy(None))

    def test_each_state_alone_turns_it_off(self):
        states = [("anchor", "stale", ("gen",)), ("anchor", "swap_gate", object()), ("anchor", "stale_fresh", {(1, 0, 0)}),
                  ("anchor", "stale_fut", Future()),       # (the probe out, its verdict not in)
                  ("conn", "swap_token", 3), ("tr", "swap", "tok"), ("tr", "swap_required", {(3, 3)}),
                  ("tr", "swap_sealed", True), ("tr", "swap_error", "limit")]
        for where, attr, value in states:
            tr, anchor, conn = self.idle()
            setattr({"tr": tr, "anchor": anchor, "conn": conn}[where], attr, value)
            self.assertTrue(deckspans.swap_busy(tr, anchor, conn), (where, attr))
            self.assertEqual(self.lane(tr, anchor, conn), (None, []), (where, attr))

    def test_redo_counts_only_inside_a_swap(self):
        """tr.redo alone is an ordinary short build's retry (GeoTracker._built content_short / exact_short, Codex r304c
        P2): the lane stays on (r3's rule turned it off); a swap's redo (redo_all after swap_begin) comes with tr.swap,
        and the lane is off then."""
        tr, anchor, conn = self.idle()
        tr.redo = {(10, 2)}
        self.assertTrue(r3_swap_busy(tr, anchor, conn), "fail-first: r3's rule was off on a lone redo")
        self.assertFalse(deckspans.swap_busy(tr, anchor, conn))
        self.assertEqual(self.lane(tr, anchor, conn)[0], (10, 1))
        tr.swap = "tok"
        self.assertTrue(deckspans.swap_busy(tr, anchor, conn))
        self.assertEqual(self.lane(tr, anchor, conn), (None, []))

    def test_the_probe_only_while_its_verdict_is_out(self):
        """anchor.stale_fut (the teleport / join probe, Codex r304c P3): off while it runs with no verdict; on once
        stale_closed (the verdict in, or stale_of gave up waiting), once it is done or cancelled, or with no probe."""
        tr, anchor, conn = self.idle()
        anchor.stale_fut, anchor.stale_closed = Future(), False
        self.assertFalse(r3_swap_busy(tr, anchor, conn), "fail-first: r3's rule named a tile while the probe ran")
        self.assertTrue(deckspans.swap_busy(tr, anchor, conn))
        anchor.stale_closed = True                   # (stale_of's wait given up: a late verdict is ignored)
        self.assertFalse(deckspans.swap_busy(tr, anchor, conn))
        self.assertEqual(self.lane(tr, anchor, conn)[0], (10, 1))
        for end in ("result", "cancel"):
            anchor.stale_fut, anchor.stale_closed = Future(), False
            if end == "result":
                anchor.stale_fut.set_result(())
            else:
                anchor.stale_fut.cancel()
            self.assertFalse(deckspans.swap_busy(tr, anchor, conn), end)
        anchor.stale_fut, anchor.stale_closed = None, False
        self.assertFalse(deckspans.swap_busy(tr, anchor, conn))

    def test_history_of_a_past_swap_does_not(self):
        """What stays on the anchor after a swap was given up or committed (never reset): the lane is not off for good
        (anchor.stale covers those while the older version is shown); conn.swap_done stays a future after a swap."""
        tr, anchor, conn = self.idle()
        anchor.stale_held, anchor.stale_why, anchor.stale_terminal = True, "block (0, 0)", "limit"
        anchor.stale_missing = {(9, 9)}
        anchor.stale_fut, anchor.stale_closed = Future(), True     # (a probe whose verdict is in)
        anchor.stale_fut.set_result(())
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        conn.swap_done = loop.create_future()       # (left pending by an abort before its wait_for)
        self.assertFalse(deckspans.swap_busy(tr, anchor, conn))
        self.assertEqual(self.lane(tr, anchor, conn)[0], (10, 1))


class StaleSwapWalkTest(unittest.TestCase):
    """The real earthd Connection.stale_swap driven through every phase with the real roads.GeoTracker, and the real
    Connection.bridge_lane asked at each await (as a pose handled there would be): no lane key in any phase but idle
    and after the swap is over (Codex r304b P2: during the terrain staging tr.swap is None, swap_required empty and
    terrain_wait 0; r2's rule named the bridge tile there)."""

    def setUp(self):
        import earthd
        self.earthd = earthd
        t = roads.GeoTracker()
        t.aid, t.clock = 1, (lambda: 100.0)
        t.sent = {(10, 2)}              # (a tile the mod has: redo_all asks it again)
        anchor = types.SimpleNamespace(id=1, frame=FRAME, stale=(), swap_gate=None, stale_fresh=set(),
                                       stale_terminal=None)
        key = (1, 0, 0)
        s = types.SimpleNamespace(hm_committed=[key], hm_sent=[key], out_dir="/nonexistent-bnge-test",
                                  hm={key: {"stale": True, "heightmap": "a.png", "ter": "a.ter"}},
                                  remove_off_loop=lambda names: list(names), retire_terrain=lambda names: None,
                                  is_abandoned=lambda aid: False, ui_pool=None, mapdata=object(), anchors={1: anchor},
                                  terrain=self.terrain)
        d = types.SimpleNamespace(lane=(1, 0.0, 0.0, {(10, 1): segs_along(0, 400, 0, 460)}), stats={})
        c = types.SimpleNamespace(s=s, roads=t, closing=False, active=1, road_patch=False, swap_token=None,
                                  swap_done=None, deck_guard=True, following=True, map_view=False, map_open=False,
                                  teleport_pending=False, decks=d, focus=(0.0, 0.0), vel=(0.0, 30.0), terrain_wait=0,
                                  SWAP_BUILD_S=600.0, SWAP_COMMIT_S=150.0, veg=types.SimpleNamespace(),
                                  signs=types.SimpleNamespace(refresh=lambda: None), terrain_msg=lambda k, i: {},
                                  send=self.send, loop=types.SimpleNamespace(run_in_executor=self.executor))
        c._block_digest = lambda info: earthd.Connection._block_digest(c, info)
        self.c, self.t, self.anchor = c, t, anchor
        self.phases = []                # (phase, the key the lane named or None)
        self.mode = "commit"

    def ask(self, phase):
        msg = {}
        self.c._lane_msg = msg
        with mock.patch.object(deckspans, "LANE_ON", True), \
                mock.patch.object(roads, "geo_wanted", lambda *a, **k: {(10, 1): 400.0}):
            self.earthd.Connection.bridge_lane(self.c, 1, None)
        self.phases.append((phase, tuple(msg.get("deckWait") or ())))

    async def terrain(self, anchor, cx, cy, lane=None):
        c, t = self.c, self.t
        self.assertIsNotNone(anchor.swap_gate)
        self.assertIsNone(t.swap)
        self.assertFalse(t.swap_required)
        self.assertEqual(c.terrain_wait, 0)
        self.ask("gate: terrain staging (tr.swap None, swap_required empty, terrain_wait 0)")
        stale, fresh = anchor.stale, anchor.stale_fresh
        anchor.stale, anchor.stale_fresh = (), set()
        self.ask("gate alone (stale and stale_fresh cleared for the ask)")
        anchor.stale, anchor.stale_fresh = stale, fresh
        await asyncio.sleep(0)
        return {"heightmap": "b.png", "ter": "b.ter"}

    def executor(self, pool, fn, *a):
        f = asyncio.get_running_loop().create_future()
        f.set_result(fn(*a))
        self.ask("gate: block digest")
        return f

    async def sleep(self, _s):
        self.ask("tr.swap set, redo building")
        if self.mode == "abort":
            self.t.swap_error = "manifest limit"
        else:
            self.t.redo.clear()         # (the tiles asked again are built)
        await self.real_sleep(0)

    def send(self, msg):
        kind = msg.get("type")
        if kind == "swap_end":
            self.ask("sealed, waiting for the mod")

            def commit():
                self.c.swap_done.set_result(True)
                self.ask("committed by the mod, swap not resumed")
            asyncio.get_running_loop().call_soon(commit)
        elif kind == "swap_abort":
            self.ask("aborting (tr.swap and swap_error set)")

    def walk(self, mode):
        self.mode = mode
        self.real_sleep = asyncio.sleep
        self.ask("idle")
        self.anchor.stale_fut, self.anchor.stale_closed = Future(), False
        self.ask("probe out, no verdict (teleport_pending already cleared)")
        self.anchor.stale, self.anchor.stale_closed = ({"id": "older"},), True     # (Server.stale_probe's verdict)
        self.anchor.stale_fut.set_result(self.anchor.stale)
        self.ask("stale detected")
        with mock.patch.object(self.earthd.asyncio, "sleep", self.sleep):
            ok = asyncio.run(self.earthd.Connection.stale_swap(self.c, self.anchor, self.anchor.stale[0], 0.0))
        return ok

    def check(self, allowed):
        for phase, named in self.phases:
            if phase in allowed:
                self.assertEqual(named, (geotiles.key(10, 1),), phase)
            else:
                self.assertEqual(named, (), phase)

    def test_committed_swap(self):
        self.assertTrue(self.walk("commit"))
        self.ask("cleared")
        got = [p for p, _n in self.phases]
        for want in ("probe out, no verdict (teleport_pending already cleared)",
                     "gate: terrain staging (tr.swap None, swap_required empty, terrain_wait 0)", "tr.swap set, redo building",
                     "sealed, waiting for the mod", "committed by the mod, swap not resumed"):
            self.assertIn(want, got)
        self.check({"idle", "cleared"})
        self.assertIsNone(self.t.swap)
        self.assertIsNone(self.anchor.swap_gate)

    def test_errored_swap(self):
        self.assertFalse(self.walk("abort"))
        self.ask("aborted (the older version again)")
        self.assertEqual(self.anchor.stale_terminal, "manifest limit")
        self.anchor.stale = ()
        self.ask("anchor left after the abort")
        self.assertIn("aborting (tr.swap and swap_error set)", [p for p, _n in self.phases])
        self.check({"idle", "anchor left after the abort"})

    def test_fail_first_r2_rule_names_the_bridge_while_staging(self):
        with mock.patch.object(deckspans, "swap_busy", r2_swap_busy):
            self.assertTrue(self.walk("commit"))
        named = dict(self.phases)
        self.assertEqual(named["gate: terrain staging (tr.swap None, swap_required empty, terrain_wait 0)"],
                         (geotiles.key(10, 1),), "fail-first: r2's rule promotes during the terrain staging")
        self.assertEqual(named["tr.swap set, redo building"], ())


class GateStagingSchedulerTest(unittest.TestCase):
    """Codex r304b's replay: the real tracker and native scheduler, a local swap whose terrain staging (anchor stale,
    swap_gate set, the tracker untouched) runs before swap_begin. r2's rule started a bridge tile (a long build) there;
    swap_begin(local) then required it and the swap waited for it. Now the starts during every swap state equal a run
    without the lane."""

    def run_(self, lane, r2_rule=False):
        v = 100 * MPH
        bridges = [(1250.0, 1290.0)]      # (28 s ahead at the start: the ordinary rank starts it after swap_begin)
        sw = {0: "gate", 4: "begin", 16: "end"}     # (pose index: staging 0-2 s, the tracker's swap 2-8 s)
        h = TrackerHarness(bridges, lane, v, length=6000.0, r2_rule=r2_rule,
                           build_s=lambda k: 40.0 if k in bkeys else 1.0,
                           swap=lambda now: sw.get(int(round(now * 2))))
        bkeys = set(h.all)
        h.drive(0.0, 44.704 * 9.5)          # (to 9.5 s: the swap ends at 8 s)
        return h, bkeys

    def test_staging_never_takes_a_slot(self):
        off, bkeys = self.run_(False)
        r2, _ = self.run_(True, r2_rule=True)
        self.assertTrue([p for p in r2.promoted if p[3]], "fail-first: r2 names a tile during the staging")
        self.assertGreater(r2.begin_due, off.begin_due + 30.0, ("fail-first: r2's swap waits on the lane's build",
                                                               r2.begin_due, off.begin_due))
        self.assertTrue(bkeys & r2.begin_required, "fail-first: swap_begin(local) required r2's lane tile")
        self.assertFalse(bkeys & off.begin_required, "precondition: without the lane the tile is not required")
        new, _ = self.run_(True)
        self.assertEqual([p for p in new.promoted if p[3]], [], "no lane key in any swap state")
        self.assertEqual(new.begin_due, off.begin_due)
        self.assertEqual(new.begin_required, off.begin_required)
        self.assertFalse(deckspans.swap_busy(new.t, new.anchor), "the lane is on again once the swap is over "
                         "(promoting again after a swap: test_off_during_a_long_local_swap_and_back_after)")
        early = [(tm, k) for tm, k, _y in new.starts if tm < 8.0]
        self.assertEqual(early, [(tm, k) for tm, k, _y in off.starts if tm < 8.0], "the starts until the swap ends")


class OrdinaryShortResultTest(unittest.TestCase):
    """Codex r304c P2's replay: the real tracker and native scheduler at 100 mph, every build's result through the real
    GeoTracker._built, one unrelated tile's first build short (content complete false: _built puts it in tr.redo with
    its short retry, ordinary driving, no swap). r3's swap_busy (any tr.redo) turned the lane off until that tile was
    built again: the bridge tile started at 16 s instead of 4 s and its 25 s build ended after the car got there. Now
    the bridge starts as with no short result at all."""

    BRIDGE = (1500.0, 1560.0)
    BRIDGE_S = 25.0

    def run_(self, lane, short=True, rule=None):
        first = {}

        def complete(k, n):
            if short and not first:
                first[k] = n            # (the first tile whose build ends: short once, whole when built again)
            return not (k in first and n == 1)
        h = TrackerHarness([self.BRIDGE], lane, 100 * MPH, build_s=lambda k: self.BRIDGE_S if k in bkeys else 4.0,
                           complete=complete, swap_rule=rule)
        bkeys = set(h.all)
        h.drive(0.0, self.BRIDGE[0])
        return h, h.first_start(bkeys), set(first), bkeys

    def test_a_short_result_mid_drive_leaves_the_lane_on(self):
        v = 100 * MPH
        arrive = self.BRIDGE[0] / v                 # (s: the car at the bridge)
        whole, t_whole, _, bkeys = self.run_(True, short=False)
        r3, t_r3, short_r3, _ = self.run_(True, rule=r3_swap_busy)
        new, t_new, short_new, _ = self.run_(True)
        self.assertEqual(whole.redo_idle, [], "precondition: no short result, no redo")
        for h, short in ((r3, short_r3), (new, short_new)):
            self.assertEqual(len(short), 1)
            self.assertFalse(short & bkeys, "precondition: the short tile is not the bridge's")
            self.assertTrue(h.redo_idle, "precondition: _built put it in tr.redo with no swap")
            self.assertLess(h.redo_idle[0][0], t_whole[0] + 0.5, "precondition: before the bridge would start")
            self.assertTrue(all(r == short for _t, r in h.redo_idle))
            self.assertTrue(all(not sw for *_x, sw in h.promoted), "no swap state anywhere")
        self.assertGreaterEqual(t_r3[0], t_whole[0] + 10.0, ("fail-first: r3's rule held the bridge back", t_r3, t_whole))
        self.assertGreater(t_r3[0] + self.BRIDGE_S, arrive, "fail-first: r3's bridge build ended after the arrival")
        self.assertEqual(t_new, t_whole, "the bridge starts as with no short result")
        self.assertEqual(new.promoted[0][:2], whole.promoted[0][:2])
        self.assertLess(t_new[0] + self.BRIDGE_S, arrive, "its build ends before the car gets there")
        self.assertLessEqual(new.max_lane_slots, deckspans.LANE_MAX)


class SwapInventoryTest(unittest.TestCase):
    """Every swap / stale state the server writes is a reviewed decision, at every place it is written: each field in
    deckspans.swap_busy or left out with its reason (REVIEWED), and each WRITE SITE of those fields (SITES: the
    function, the field, the kind of write and its order there) checked against that reason. A new field (a swap_* /
    stale* attribute written in earthd.py, an Anchor field, a GeoTracker swap_* / redo* attribute, a tracker method
    stale_swap / stale_run call) or a new write of a reviewed field anywhere fails here until it is reviewed (Codex
    r304b P2: the lane's swap gate missed anchor.swap_gate; r304c: a second kind of tr.redo write, _built's ordinary
    short retries, hid behind the field's one entry). Writes the AST cannot see: native road_geo's
    tr.redo.intersection_update(tr.sent) (host/trackers/roads.rs: only removes) and writes through getattr / setattr /
    __dict__ (none of these fields)."""

    BUSY = "in swap_busy"
    REVIEWED = {
        # earthd Anchor fields
        "Anchor.stale": BUSY,
        "Anchor.swap_gate": BUSY,
        "Anchor.stale_fresh": BUSY,
        "Anchor.stale_fut": BUSY,
        "Anchor.stale_closed": BUSY,
        "Anchor.stale_missing": "tiles the older version lacks: history, never cleared; anchor.stale while it matters",
        "Anchor.stale_why": "what forces the swap early: never reset; anchor.stale while it matters",
        "Anchor.stale_terminal": "a swap given up for good: never reset; anchor.stale stays (gen,) then",
        "Anchor.stale_held": "a swap was given up: never reset; anchor.stale is (gen,) again then",
        # attribute writes anywhere in earthd.py
        "earthd anchor.stale": BUSY,
        "earthd anchor.swap_gate": BUSY,
        "earthd anchor.stale_closed": BUSY,
        "earthd anchor.stale_why": "never reset (see Anchor.stale_why)",
        "earthd anchor.stale_fut": BUSY,
        "earthd anchor.stale_held": "never reset (see Anchor.stale_held)",
        "earthd anchor.stale_terminal": "never reset (see Anchor.stale_terminal)",
        "earthd anchor.stale_fresh": BUSY,
        "earthd anchor.stale_missing": "never cleared (see Anchor.stale_missing)",
        "earthd self.swap_token": BUSY,
        "earthd self.swap_done": "never reset after a swap: swap_token covers the same window",
        "earthd self.swap_serial": "a counter",
        "earthd self.swap_gen": "the mod's capability (hello.swapGen), not a state",
        # roads.GeoTracker
        "GeoTracker self.swap": BUSY,
        "GeoTracker self.swap_required": BUSY,
        "GeoTracker self.swap_sealed": BUSY,
        "GeoTracker self.swap_error": BUSY,
        "GeoTracker self.redo": "not a swap state alone (_built's ordinary short retries, Codex r304c P2); every "
                                "swap-owned write is made while tr.swap is set (SITES)",
        "GeoTracker self.swap_epoch": "a counter",
        "GeoTracker self.swap_held": "filled only while tr.swap is set",
        "GeoTracker self.swap_staged": "a count, reset at swap_begin",
        "GeoTracker self.swap_versions": "filled only while tr.swap is set",
        "GeoTracker self.swap_prior": "filled only while tr.swap is set",
        "GeoTracker self.swap_acquired": "filled only while tr.swap is set",
        "GeoTracker self.swap_decks": "filled only while tr.swap is set",
        "GeoTracker self.swap_abort_redo": "filled only while tr.swap is set",
        "GeoTracker self.swap_deferred": "read only while swap_sealed",
        "GeoTracker self.swap_deferred_content": "filled only while tr.swap / swap_sealed is set",
        # the tracker calls of stale_run / stale_swap
        "stale_swap tr.swap_begin()": "sets tr.swap (and swap_required for a local swap)",
        "stale_swap tr.redo_all()": "fills tr.redo, after swap_begin: tr.swap is set",
        "stale_swap tr.swap_ready()": "a read",
        "stale_swap tr.seal_swap()": "sets tr.swap_sealed",
        "stale_swap tr.swap_end()": "clears them all",
    }
    # Every write site: '<file> <function> <base>.<field> <write>[ #n]' (n: its order among the same writes in that
    # function; '=' an assignment, '[]=' an item set, a method name a change in place) -> what it does to the lane.
    SITES = {
        # earthd.py
        "earthd Server.stale_probe anchor.stale_closed =": "the verdict, with anchor.stale under _stale_lock: the "
                                                          "probe term ends",
        "earthd Server.stale_probe anchor.stale =": "the verdict: an older version shown, busy",
        "earthd Server.stale_of anchor.stale_closed =": "the wait given up: a late verdict is ignored, the probe term ends",
        "earthd Server.stale_wait_swap anchor.stale_why =": "asks stale_run for the swap; only while anchor.stale",
        "earthd Server.build_roads_geo anchor.stale_missing add": "a tile built behind (only while stale: st)",
        "earthd Connection.__init__ self.swap_gen =": "no capability yet",
        "earthd Connection.__init__ self.swap_token =": "None: idle",
        "earthd Connection.__init__ self.swap_done =": "None",
        "earthd worldhello.rs self.swap_gen =": "the mod's hello, set by the native connection adapter",
        "earthd Connection._prepare_anchor anchor.stale_fut =": "the probe out: busy until its verdict, stale_of's "
                                                               "give-up or the future done",
        "earthd Connection.stale_run anchor.stale =": "(): the anchor left, nothing swapped",
        "earthd Connection.stale_run anchor.stale_held =": "after a failed stale_swap: anchor.stale is (gen,) again",
        "earthd Connection.stale_swap self.swap_serial =": "the next token",
        "earthd Connection.stale_swap anchor.swap_gate = #1": "an Event before the terrain builds: busy",
        "earthd Connection.stale_swap anchor.stale_fresh add": "a block built as this version's: busy (and swap_gate)",
        "earthd Connection.stale_swap anchor.stale_fresh discard": "that build over (swap_gate still set)",
        "earthd Connection.stale_swap self.swap_done =": "the commit's future (swap_token set beside it)",
        "earthd Connection.stale_swap self.swap_token = #1": "the barrier: busy",
        "earthd Connection.stale_swap anchor.stale = #1": "() at the barrier: swap_gate, swap_token and tr.swap hold it",
        "earthd Connection.stale_swap anchor.stale_terminal =": "a manifest limit: anchor.stale (gen,) again just after",
        "earthd Connection.stale_swap anchor.stale = #2": "(gen,) on an abort: busy (the older version again)",
        "earthd Connection.stale_swap self.swap_token = #2": "None in finally: the swap is over",
        "earthd Connection.stale_swap anchor.swap_gate = #2": "None in finally: the swap is over",
        # roads.GeoTracker
        "GeoTracker __init__ self.redo =": "empty",
        "GeoTracker __init__ self.swap =": "None",
        "GeoTracker __init__ self.swap_held =": "empty",
        "GeoTracker __init__ self.swap_staged =": "0",
        "GeoTracker __init__ self.swap_versions =": "empty",
        "GeoTracker __init__ self.swap_prior =": "empty",
        "GeoTracker __init__ self.swap_acquired =": "empty",
        "GeoTracker __init__ self.swap_decks =": "empty",
        "GeoTracker __init__ self.swap_error =": "None",
        "GeoTracker __init__ self.swap_epoch =": "0",
        "GeoTracker __init__ self.swap_abort_redo =": "empty",
        "GeoTracker __init__ self.swap_deferred_content =": "empty",
        "GeoTracker __init__ self.swap_required =": "empty",
        "GeoTracker __init__ self.swap_sealed =": "False",
        "GeoTracker reskin self.swap_deferred =": "under swap_sealed",
        "GeoTracker reskin self.swap_deferred update": "under swap_sealed",
        "GeoTracker redo_all self.redo =": "swap-owned: only stale_swap calls it, after swap_begin (tr.swap set)",
        "GeoTracker swap_begin self.swap =": "the token: busy",
        "GeoTracker swap_begin self.swap_held =": "empty, tr.swap set",
        "GeoTracker swap_begin self.swap_staged =": "0",
        "GeoTracker swap_begin self.swap_epoch =": "+1",
        "GeoTracker swap_begin self.swap_required =": "a local swap's tiles: busy",
        "GeoTracker swap_begin self.swap_versions clear": "tr.swap set",
        "GeoTracker swap_begin self.swap_prior clear": "tr.swap set",
        "GeoTracker swap_begin self.swap_deferred_content clear": "tr.swap set",
        "GeoTracker swap_begin self.swap_abort_redo =": "tr.swap set",
        "GeoTracker swap_begin self.swap_error =": "None",
        "GeoTracker seal_swap self.swap_sealed =": "True: busy (and on_pose starts nothing)",
        "GeoTracker seal_swap self.swap_deferred =": "swap_sealed set",
        "GeoTracker seal_swap self.swap_staged =": "+1 a staged deck, swap_sealed set",
        "GeoTracker _remember_swap_tile self.swap_prior []=": "callers under tr.swap (replacing / local_swap)",
        "GeoTracker swap_end self.swap =": "None: over",
        "GeoTracker swap_end self.swap_held =": "emptied",
        "GeoTracker swap_end self.swap_versions =": "emptied",
        "GeoTracker swap_end self.swap_prior =": "emptied",
        "GeoTracker swap_end self.swap_acquired =": "emptied",
        "GeoTracker swap_end self.swap_decks clear": "emptied",
        "GeoTracker swap_end self.swap_error =": "None",
        "GeoTracker swap_end self.swap_deferred_content =": "emptied",
        "GeoTracker swap_end self.swap_abort_redo clear": "emptied",
        "GeoTracker swap_end self.swap_required clear": "emptied",
        "GeoTracker swap_end self.swap_sealed =": "False",
        "GeoTracker swap_end self.swap_epoch =": "+1 on an abort (its jobs discarded)",
        "GeoTracker swap_end self.redo clear": "an abort: the swap's redo emptied (asked again as ordinary content)",
        "GeoTracker again self.swap_deferred_content update": "under swap_sealed",
        "GeoTracker again self.redo update": "swap-owned: under tr.swap",
        "GeoTracker again self.swap_abort_redo update": "under tr.swap",
        "GeoTracker on_pose.start self.redo add": "swap-owned: under tr.swap (a held tile's skin rebuilt as a unit)",
        "GeoTracker on_pose.start self.swap_required add": "under tr.swap",
        "GeoTracker _drop_tile self.swap_acquired pop": "a removal",
        "GeoTracker _drop_tile self.swap_decks pop": "a removal",
        "GeoTracker _drop_tile self.swap_required discard": "a removal",
        "GeoTracker _drop_tile self.swap_abort_redo discard": "a removal",
        "GeoTracker _drop_tile self.swap_versions pop": "a removal",
        "GeoTracker _drop_tile self.swap_prior pop": "a removal",
        "GeoTracker _drop_tile self.swap_held pop": "a removal",
        "GeoTracker _drop_tile self.redo discard": "a removal",
        "GeoTracker _built self.swap_error =": "a swap job's manifest limit: only snapshot jobs (started under tr.swap; "
                                             "on_pose starts none while sealed)",
        "GeoTracker _built self.swap_required add #1": "under local_swap (tr.swap set)",
        "GeoTracker _built self.swap_versions pop #1": "under local_swap",
        "GeoTracker _built self.redo add #1": "swap-owned: a local swap's short result (local_swap: tr.swap set)",
        "GeoTracker _built self.redo add #2": "swap-owned: an exact part of a held tile (key in swap_held: tr.swap set)",
        "GeoTracker _built self.redo discard": "the tile built again: a removal",
        "GeoTracker _built self.swap_held pop": "a removal",
        "GeoTracker _built self.swap_decks pop": "a removal",
        "GeoTracker _built self.swap_decks []=": "under stage_deck (tr.swap set)",
        "GeoTracker _built self.swap_acquired []=": "under tr.swap",
        "GeoTracker _built self.swap_held []= #1": "held_content: replacing (tr.swap set)",
        "GeoTracker _built self.swap_versions pop #2": "a removal",
        "GeoTracker _built self.redo add #3": "ORDINARY: a short content result's retry in normal driving (Codex "
                                              "r304c P2): not swap state",
        "GeoTracker _built self.redo add #4": "ORDINARY: a short exact result's retry in normal driving: not swap state",
        "GeoTracker _built self.swap_required add #2": "under local_swap",
        "GeoTracker _built self.swap_versions pop #3": "a removal",
        "GeoTracker _built self.swap_staged =": "+1 under tr.swap",
        "GeoTracker _built self.swap_versions []=": "local_swap or key in swap_held (tr.swap set)",
        "GeoTracker _built self.swap_held []= #2": "replacing (tr.swap set)",
    }
    MUT = {"add", "discard", "update", "clear", "pop", "append", "remove", "difference_update", "intersection_update",
           "setdefault"}

    def sites(self, tree, prefix, keep):
        """[site key] of every write of an attribute keep(base, attr) accepts under tree: assignments (also in a tuple,
        augmented or annotated), item sets / deletes and in-place changes (MUT), keyed by the enclosing function
        (nested: outer.inner), the base and field, the kind of write, and its order among the same in that function."""
        out = []

        def owner(e):
            if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and keep(e.value.id, e.attr):
                return f"{e.value.id}.{e.attr}"
            return None

        def visit(node, scope):
            for n in ast.iter_child_nodes(node):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    visit(n, scope + [n.name])
                    continue
                where = f"{prefix} {'.'.join(scope) or '<module>'}"
                targets = (n.targets if isinstance(n, (ast.Assign, ast.Delete)) else
                           [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else [])
                op = "del" if isinstance(n, ast.Delete) else "="
                for t in targets:
                    for e in (t.elts if isinstance(t, ast.Tuple) else [t]):
                        sub = isinstance(e, ast.Subscript)
                        o = owner(e.value if sub else e)
                        if o:
                            out.append(f"{where} {o} {'[]' if sub else ''}{op}")
                for c in ([n] if isinstance(n, ast.Call) else []):
                    if isinstance(c.func, ast.Attribute) and c.func.attr in self.MUT:
                        o = owner(c.func.value)
                        if o:
                            out.append(f"{where} {o} {c.func.attr}")
                visit(n, scope)
        visit(tree, [])
        seen, total = {}, {}
        for k in out:
            total[k] = total.get(k, 0) + 1
        keys = []
        for k in out:
            seen[k] = seen.get(k, 0) + 1
            keys.append(f"{k} #{seen[k]}" if total[k] > 1 else k)
        return keys

    def trees(self):
        here = Path(__file__).resolve().parents[1]
        e = ast.parse((here / "earthd.py").read_text())
        r = ast.parse((here / "roads.py").read_text())
        g = next(n for n in r.body if isinstance(n, ast.ClassDef) and n.name == "GeoTracker")
        return e, g

    def all_sites(self):
        e, g = self.trees()
        # Negotiation writes the same Connection fields through PyO3 now.
        # Keep the adapter in the inventory, including repeated writes.
        adapter = Path(__file__).resolve().parents[2] / "native/earthfast/src/host/worldhello.rs"
        fields = re.findall(r'\.setattr\(\s*"((?:swap|stale)\w*)"', adapter.read_text(encoding="utf-8"))
        return ([f"earthd worldhello.rs self.{field} =" for field in fields]
                + self.sites(e, "earthd", lambda b, a: a.startswith(("stale", "swap")) and b != "info")
                + self.sites(g, "GeoTracker", lambda b, a: b == "self" and a.startswith(("swap", "redo"))))

    def inventory(self):
        """The fields: Anchor's declarations, every field written (all_sites) and stale_swap / stale_run's tr calls."""
        e, _g = self.trees()
        cls = {n.name: n for n in e.body if isinstance(n, ast.ClassDef)}
        found = {f"Anchor.{n.target.id}" for n in cls["Anchor"].body
                 if isinstance(n, ast.AnnAssign) and n.target.id.startswith(("stale", "swap"))}
        for site in self.all_sites():
            file, _fn, field = site.split(" ")[:3]
            found.add(f"{file} {field}")
        for m in cls["Connection"].body:
            if getattr(m, "name", None) in ("stale_start", "stale_run", "stale_swap"):
                for n in ast.walk(m):
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                            and isinstance(n.func.value, ast.Name) and n.func.value.id == "tr":
                        found.add(f"stale_swap tr.{n.func.attr}()")
        return found

    def test_every_swap_state_is_reviewed(self):
        found = self.inventory()
        self.assertEqual(found - set(self.REVIEWED), set(), "a new swap / stale state: add it to swap_busy or "
                                                            "give its reason here")
        self.assertEqual(set(self.REVIEWED) - found, set(), "a reviewed entry no longer exists: drop it")

    def test_every_write_site_is_reviewed(self):
        """Per write site, not per field (Codex r304c P3): a new write of a reviewed field, in a new function or a
        second one in the same function, fails here until its own line says what it does to the lane."""
        got = self.all_sites()
        self.assertEqual(len(got), len(set(got)))
        self.assertEqual(sorted(set(got) - set(self.SITES)), [], "a write site not reviewed: give its reason in SITES")
        self.assertEqual(sorted(set(self.SITES) - set(got)), [], "a reviewed write site no longer exists: drop it")
        for site in self.SITES:
            file, _fn, field = site.split(" ")[:3]
            self.assertIn(f"{file} {field}", self.REVIEWED, site)

    def test_a_new_write_of_a_reviewed_field_fails(self):
        """The fail-first of the per-site rule: one more tr.redo.add in _built (the field already reviewed, which r3's
        per-field inventory accepted) and a redo write in a new function are both new sites."""
        e, g = self.trees()
        built = next(n for n in g.body if getattr(n, "name", None) == "_built")
        extra = ast.parse("self.redo.add(key)").body[0]
        built.body.append(extra)
        g.body.append(ast.parse("def ordinary_retry(self, key):\n    self.redo.add(key)").body[0])
        got = set(self.sites(g, "GeoTracker", lambda b, a: b == "self" and a.startswith(("swap", "redo"))))
        new = got - set(self.SITES)
        self.assertIn("GeoTracker _built self.redo add #5", new)
        self.assertIn("GeoTracker ordinary_retry self.redo add", new)
        fields = {" ".join(s.split(" ")[:3:2]) for s in got}
        self.assertLessEqual(fields, set(self.REVIEWED), "r3's field-level check alone would have passed")

    def test_swap_busy_reads_every_busy_state(self):
        here = Path(__file__).resolve().parents[1]
        tree = ast.parse((here / "deckspans.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "swap_busy")
        read = {(n.args[0].id, n.args[1].value) for n in ast.walk(fn)
                if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "getattr"
                and isinstance(n.args[0], ast.Name) and isinstance(n.args[1], ast.Constant)}
        base = {"Anchor": "anchor", "earthd anchor": "anchor", "earthd self": "conn", "GeoTracker self": "tr"}
        for name, why in self.REVIEWED.items():
            owner, attr = name.rsplit(".", 1)
            if why == self.BUSY:
                self.assertIn((base[owner], attr), read, name)
            elif owner in base:
                self.assertNotIn((base[owner], attr), read, f"{name} is read by swap_busy but not marked busy")


class WarmFirstTest(unittest.TestCase):
    def test_moves_listed_cells_up_adds_none(self):
        import earthd
        import mapcells
        K = [mapcells.CellKey(14, i, 0) for i in range(8)]
        self.assertEqual(earthd.warm_first(K, 2, [(14, 6, 0), (14, 4, 0), (14, 99, 0), (14, 6, 0)]),
                         K[:2] + [K[6], K[4]] + [K[2], K[3], K[5], K[7]])
        self.assertEqual(earthd.warm_first(K, 2, [(14, 1, 0)]), K, "already among the car's own: unchanged")
        self.assertEqual(earthd.warm_first(K, 2, [(14, 99, 0)]), K)

    def test_warm_roads_same_cells_lane_ones_first(self):
        """Server.warm_roads: first=None is today's list; with first the same cells, the lane's right after the car's
        own."""
        import earthd
        anchor = types.SimpleNamespace(id=1, lat=FRAME.lat0, lon=FRAME.lon0, frame=FRAME)
        got = {}
        for name, first in (("none", None), ("empty", []), ("lane", "pick")):
            q = queue.Queue()
            fake = types.SimpleNamespace(grader_for=lambda a: object(), layout=types.SimpleNamespace(block=64),
                                         block_pools=[(object(), q)], road_pool=object())
            if first == "pick":
                far = got["none"][-1]           # (a ring cell, listed last today)
                first = [tuple(far)]
            earthd.Server.warm_roads(fake, anchor, 0.0, 0.0, 0.0, 30.0, tree=None, first=first)
            got[name] = q.get_nowait()[3]
        self.assertEqual(got["none"], got["empty"])
        self.assertEqual(sorted(got["lane"]), sorted(got["none"]))
        self.assertNotEqual(got["lane"], got["none"])
        self.assertIn(tuple(got["none"][-1]), [tuple(k) for k in got["lane"][:len(got["lane"]) - 1]])


if __name__ == "__main__":
    unittest.main()
