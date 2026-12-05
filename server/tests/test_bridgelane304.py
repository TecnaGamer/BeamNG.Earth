"""The bridge-ahead lane (tq304; deckspans.lane_pick, Spans.lane, earthd Connection.bridge_lane, warm_first): a bridge's
road tile on the car's path is started before older queued tiles; scheduling only (no tile added, the message's other
fields and every job argument as without it), off by BNGE_BRIDGE_LANE=0."""
import math
import queue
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


def tracker(car_m, aid=1, at=(0.0, 0.0), sent=(), building=(), retry=None):
    return types.SimpleNamespace(aid=aid, car_m=dict(car_m), car_at=at, sent=set(sent), building=set(building),
                                 retry=dict(retry or {}))


NORTH = np.array([[0.0, 0.0], [0.0, 5000.0]])     # the predicted path: straight north


def pick(tr, bridges, vy=30.0, vx=0.0, x=0.0, y=0.0, path=NORTH, guard=False, busy=False, now=100.0, aid=1,
         lane_aid=1, at=(0.0, 0.0)):
    return deckspans.lane_pick(tr, aid, x, y, vx, vy, (lane_aid, at[0], at[1], bridges), path, guard, busy, now)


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
        self.assertEqual(deckspans.lane_pick(self.tr, 1, 0, 0, 0, 30, None, NORTH, False, False, 100.0), (None, []))

    def test_teleport_or_stale_route_or_snapshot(self):
        """The tracker's route (the last pose's) or the snapshot made far from the car (a teleport, a long stall)."""
        far = deckspans.LANE_STALE_M + 1.0
        self.assertEqual(pick(tracker(self.tr.car_m, at=(0.0, -far)), self.b), (None, []))
        self.assertEqual(pick(self.tr, self.b, at=(0.0, -deckspans.RADIUS_M - 1.0)), (None, []))
        self.assertEqual(pick(tracker({}), self.b), (None, []))
        tr = tracker(self.tr.car_m)
        del tr.car_at
        self.assertEqual(pick(tr, self.b), (None, []))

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
        self.assertEqual(pick(tracker({}), b, vy=200 * MPH), (None, []), "only tiles the tracker's route wants (I2)")

    def test_sent_building_cooling(self):
        self.assertEqual(pick(tracker(self.tr.car_m, sent={(10, 1)}), self.b), (None, []))
        self.assertEqual(pick(tracker(self.tr.car_m, building={(10, 1)}), self.b), (None, [(10, 1)]))
        cool = tracker(self.tr.car_m, retry={(10, 1): 101.0})
        self.assertEqual(pick(cool, self.b, now=100.0), (None, [(10, 1)]), "never the guard's immediate retry")
        self.assertEqual(pick(cool, self.b, now=101.5)[0], (10, 1), "its cooldown over")

    def test_nearest_first_one_key_a_pose_and_the_cap(self):
        """Multiple bridges: the nearest by route (ties by key) alone; while LANE_MAX bridge tiles build, none."""
        b = {(10, 1): segs_along(0, 400, 0, 460), (10, 3): segs_along(0, 700, 0, 760),
             (10, 0): segs_along(0, 200, 0, 260), (11, 0): segs_along(0, 200, 0, 260)}
        car = {(10, 1): 400.0, (10, 3): 700.0, (10, 0): 200.0, (11, 0): 200.0}
        self.assertEqual(pick(tracker(car), b), ((10, 0), [(10, 0), (11, 0)]))
        self.assertEqual(pick(tracker(car, building={(10, 0)}), b)[0], (11, 0))
        self.assertEqual(pick(tracker(car, building={(10, 0), (11, 0)}), b), (None, [(10, 0), (11, 0)]))
        self.assertEqual(pick(tracker(car, building={(10, 0), (50, 50)}), b)[0], (11, 0), "other tiles do not count")

    def test_deterministic_whatever_the_dict_order(self):
        rng = np.random.default_rng(3)
        keys = [(int(a), int(b)) for a, b in rng.integers(0, 50, (12, 2))]
        b = {k: segs_along(0, 100 + 50 * i, 0, 140 + 50 * i) for i, k in enumerate(keys)}
        car = {k: 100.0 + 50 * (i % 3) for i, k in enumerate(keys)}
        want = pick(tracker(car), b)
        for _ in range(5):
            order = list(b)
            rng.shuffle(order)
            self.assertEqual(pick(tracker(car), {k: b[k] for k in order}), want)

    def test_path_test_equals_brute_force(self):
        """_on_path's leg box prefilter drops no leg that a step is within PATH_TOL_M of (random steps and paths)."""
        rng = np.random.default_rng(7)

        def brute(segs, path):
            for s in segs:
                m = (s[:2] + s[2:]) / 2
                d = s[2:] - s[:2]
                best = None
                for a, b in zip(path[:-1], path[1:]):
                    ab = b - a
                    L2 = float(ab @ ab)
                    if L2 <= 1e-12:
                        continue
                    t = min(1.0, max(0.0, float((m - a) @ ab) / L2))
                    dist = float(np.hypot(*(a + t * ab - m)))
                    if best is None or dist < best[0]:
                        best = (dist, ab)
                if best and best[0] <= deckspans.PATH_TOL_M and \
                        abs(float(d @ best[1])) / (np.hypot(*d) * np.hypot(*best[1])) >= deckspans.PATH_ALIGN:
                    return True
            return False
        for _ in range(300):
            path = np.cumsum(rng.uniform(-40, 40, (int(rng.integers(2, 12)), 2)), 0)
            segs = rng.uniform(-150, 150, (int(rng.integers(1, 6)), 4))
            self.assertEqual(deckspans._on_path(segs, path), brute(segs, path))

    def test_at_most_lane_tests_tiles_tested(self):
        b = {(10, i): segs_along(-60, 100 + 10 * i, 60, 100 + 10 * i) for i in range(deckspans.LANE_TESTS)}
        b[(11, 0)] = segs_along(0, 400, 0, 460)                 # (on the path, behind LANE_TESTS overpass tiles)
        car = {k: 100.0 + i for i, k in enumerate(sorted(b))}
        car[(11, 0)] = 400.0
        self.assertEqual(pick(tracker(car), b), (None, []))
        self.assertEqual(pick(tracker(car, sent={(10, 0)}), b)[0], (11, 0), "tested once a nearer one is sent")

    def test_lane_path(self):
        p = deckspans.lane_path(None, 1.0, 2.0, 0.0, 10.0, 300.0)
        self.assertEqual(p.tolist(), [[1.0, 2.0], [1.0, 302.0]])
        self.assertEqual(len(deckspans.lane_path(None, 0.0, 0.0, 0.0, 0.0, 0.0)), 0)
        tree = types.SimpleNamespace(mpp_xy=lambda: np.array([[0.0, 0.0], [5.0, 50.0], [9.0, 99.0]]))
        self.assertEqual(deckspans.lane_path(tree, 0.0, 0.0, 0.0, 10.0, 300.0).shape, (3, 2))
        one = types.SimpleNamespace(mpp_xy=lambda: np.zeros((1, 2)))
        self.assertEqual(len(deckspans.lane_path(one, 0.0, 0.0, 0.0, 10.0, 300.0)), 2, "a short tree: heading line")


def bridge_feats(bridges, length=8000.0):
    """A road north from (0, 0) with the given bridge pieces (y0, y1) on it, and one road west to east at y=over
    for each 'over' bridge."""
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
    build_s, BUILD_PER_POSE at once; poses at 2 Hz; the lane as Connection.bridge_lane runs it (the Spans snapshot
    remade every MOVE_M from the bridge steps within RADIUS_M + CELL_MARGIN_M of the car: the cells read)."""

    def __init__(self, bridges, lane, v, build_s=2.5, guard=None, busy=None):
        self.t = roads.GeoTracker()
        self.t.pool = object()
        self.lane_on, self.v, self.build_s = lane, v, build_s
        self.guard, self.busy = guard or (lambda now: None), busy or (lambda now: False)
        f = bridge_feats(bridges)
        self.all = deckspans.bridge_tiles(FRAME, deckspans.cell_pieces(f, FRAME))
        self.snap, self.snap_y = None, None
        self.now, self.done = 0.0, {}
        self.starts = []            # (time, key, y of the car)
        self.promoted, self.lane_started = [], set()     # (lane_started: lane jobs in flight)
        self.max_lane_slots = 0
        self.wanted_each = []       # (keys wanted by the pose, deck_first) per pose
        self.conn = types.SimpleNamespace(s=None, send=lambda m: None)
        h = self

        class Loop:
            def now(self):
                return h.now

            def run_in_executor(self, _pool, _build, aid, gx, gy, content, skin, make):
                h.starts.append((h.now, (gx, gy), h.y))
                h.done[(gx, gy)] = h.now + h.build_s
                return Future()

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

    def pose(self, y):
        t, now = self.t, self.now
        self.y = y
        for k, at in list(self.done.items()):
            if at <= now:
                del self.done[k]
                t.building.discard(k)
                t.futs.pop(k, None)
                t.sent.add(k)
                t.skins.add(k)          # (content and skin in: GeoTracker._built's whole result)
                self.lane_started.discard(k)
        if self.snap_y is None or abs(y - self.snap_y) >= deckspans.MOVE_M:
            self.snap, self.snap_y = self.snapshot(y), y
        msg = {}
        g = self.guard(now)
        if g is not None:
            msg["deckWait"] = [geotiles.key(*g)]
        with mock.patch.object(deckspans, "LANE_ON", self.lane_on):
            guard = bool(deckspans.wait_keys(msg.get("deckWait")))
            path = deckspans.lane_path(None, 0.0, y, 0.0, self.v, deckspans.LANE_S * self.v)
            key, _plan = deckspans.lane_pick(t, 1, 0.0, y, 0.0, self.v, self.snap, path, guard, self.busy(now), now)
        if key is not None:
            msg["deckWait"] = [geotiles.key(*key)]
            self.promoted.append((now, key, set(t.car)))
        t.deck_first = deckspans.wait_keys(msg.get("deckWait"))       # (host/trackers/pose.rs)
        n0 = len(self.starts)
        t.on_pose(self.conn, 1, 0.0, y, self.loop, None, vel=(0.0, self.v), frame=FRAME, ground_busy=self.busy(now))
        new = [k for _t, k, _y in self.starts[n0:]]
        if key is not None and key in new:
            self.lane_started.add(key)
        self.max_lane_slots = max(self.max_lane_slots, len(t.building & self.lane_started))
        wanted = {k for k, at in (t.__dict__.get("wanted_at") or {}).items() if at == now}
        self.wanted_each.append((wanted, set(t.deck_first), new))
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
    more than LANE_MAX slots, never starts a tile the tracker did not want, and the tile under the car still starts."""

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

    def test_no_tile_the_tracker_did_not_want_and_the_car_tile_still_starts(self):
        """I2 / I3 on a drive over several bridges (a long one across tiles): every started tile was wanted by its
        pose or the deck set (whose lane key was in the previous pose's route); at most LANE_MAX lane slots; the tile
        under the car starts every time a pose has it unbuilt and a slot free."""
        v = 100 * MPH
        h = TrackerHarness([(900.0, 960.0), (1500.0, 2300.0), (3100.0, 3140.0)], True, v, build_s=6.0)
        h.drive(0.0, 3000.0)
        self.assertGreaterEqual(len(h.promoted), 3)
        self.assertLessEqual(h.max_lane_slots, deckspans.LANE_MAX)
        for wanted, deck, new in h.wanted_each:
            for k in new:
                self.assertTrue(k in wanted or k in deck, k)
        for _now, key, prev_car in h.promoted:
            self.assertIn(key, prev_car, "a lane key is a tile the last pose's route wanted")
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


class ConnectionLaneTest(unittest.TestCase):
    """earthd Connection.bridge_lane: deckWait written only when the guard waits on nothing; every gate off."""

    def conn(self, **kw):
        import earthd
        tr = tracker({(10, 1): 400.0}, aid=1)
        tr.geo = True
        tr.clock = lambda: 100.0
        d = types.SimpleNamespace(lane=(1, 0.0, 0.0, {(10, 1): segs_along(0, 400, 0, 460)}), stats={})
        c = types.SimpleNamespace(deck_guard=True, active=1, following=True, map_view=False, map_open=False,
                                  teleport_pending=False, decks=d, roads=tr, focus=(0.0, 0.0), vel=(0.0, 30.0),
                                  terrain_wait=0, s=types.SimpleNamespace(mapdata=object()))
        for k, v in kw.items():
            setattr(c, k, v)
        return c, earthd.Connection.bridge_lane

    def run_lane(self, msg, tree=None, **kw):
        c, f = self.conn(**kw)
        c._lane_msg = msg
        with mock.patch.object(deckspans, "LANE_ON", True):
            got = f(c, 1, tree)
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

    def test_the_guard_keys_kept(self):
        k = geotiles.key(5, 5)
        msg = {"deckWait": [k]}
        self.assertEqual(self.run_lane(msg), None)
        self.assertEqual(msg, {"deckWait": [k]})

    def test_every_gate_leaves_the_message(self):
        gates = [{"deck_guard": False}, {"active": 2}, {"following": False}, {"map_view": True}, {"map_open": True},
                 {"teleport_pending": True}, {"terrain_wait": 1}, {"vel": (0.0, 0.0)}, {"decks": None},
                 {"roads": types.SimpleNamespace(geo=False)}, {"s": types.SimpleNamespace(mapdata=None)}]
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
        tree = types.SimpleNamespace(mpp_xy=lambda: np.array([[0.0, 0.0], [0.0, 200.0], [600.0, 300.0]]))
        msg = {}
        self.assertIsNone(self.run_lane(msg, tree=tree))
        self.assertEqual(msg, {})

    def test_kill_switch_read_at_import(self):
        import subprocess
        here = Path(__file__).resolve().parents[1]
        for env, want in (("0", "False"), ("1", "True"), ("", "True")):
            out = subprocess.run([sys.executable, "-c", "import deckspans; print(deckspans.LANE_ON)"], cwd=here,
                                 env={"BNGE_BRIDGE_LANE": env, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), want, out.stderr[-400:])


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
