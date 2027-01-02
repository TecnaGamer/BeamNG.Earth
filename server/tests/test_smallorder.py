"""tq435 slice A: the small tier's road processes (the compact layout, far geotiles and trees in the 2 road processes)
take their jobs by class (smallorder.py): the far geotiles after the road tiles, signs and the navigation graph (low
class, with an aging bound), a trees batch in a bounded 'soon' lane; a teleport drops the old place's queued far and
tree jobs. Every other layout and route keeps today's submits and order (T2), and the change stays outside
revisit.source_closure (T4: kept roads, trees, plans and far tiles keep their keys)."""
import concurrent.futures
import os
import re
import sys
import threading
import unittest
import unittest.mock
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..")
sys.path.insert(0, SERVER)
import blockworker  # noqa: E402
import earthd  # noqa: E402
import pools  # noqa: E402
import revisit  # noqa: E402
import smallorder  # noqa: E402

N, L, F, S = smallorder.NORMAL, smallorder.LOW, smallorder.FAR, smallorder.SOON


def simulate(lanes, script, slots=2, until=None, on_done=None):
    """A fake scheduler of `slots` slots over lanes (smallorder.Lanes), on a fake clock: script = [(t submit, name,
    lane, seconds, tag)]. Returns {name: (start, how, n)} (n: the start's rank). Asserts work conservation at every event (no slot idle while a
    job waits, but a soon or low job inside its grace: lanes.grace_s, tq528 D6 R1; the clock then wakes at
    lanes.due) and the soon lane's bound (one soon job running at once while normal jobs wait). on_done(name, t):
    script events a finished job adds (a tracker that submits another tile when one comes back). An event of lane
    "cancel" cancels the queued job name at t (its future cancelled while it waits: lanes.dead true for it from then,
    pick's alive false when it reaches it)."""
    events = sorted(script, key=lambda e: e[0])
    running = []                # [(finish t, name, how)]
    starts = {}
    cancelled = set()
    if any(e[2] == "cancel" for e in events):
        lanes.dead = lambda it: it[0] in cancelled      # (the roads-first pool's: fut.cancelled(), notifying nothing)
    i, now = 0, 0.0
    while i < len(events) or running or not lanes.empty():
        nxt = [running[0][0]] if running else []
        if i < len(events):
            nxt.append(events[i][0])
        due = lanes.due(now)
        if due is not None and len(running) < slots:
            assert due > now, (due, now)
            nxt.append(due)     # (a free slot's loop wakes when the first job in grace is due, no submit needed)
        now = min(nxt)
        if until is not None and now > until:
            break
        while running and running[0][0] <= now:
            _t, _n, how = running.pop(0)
            lanes.done(how)
            if on_done is not None:
                events[i:] = sorted(events[i:] + list(on_done(_n, now)), key=lambda e: e[0])
        while i < len(events) and events[i][0] <= now:
            t, name, lane, dur, tag = events[i]
            if lane == "cancel":
                cancelled.add(name)
            else:
                lanes.put((name, dur), lane, t, tag)
            i += 1
        while len(running) < slots:
            got = lanes.pick(now, alive=(lambda it: it[0] not in cancelled) if cancelled else None)
            if got is None:
                break
            (name, dur), how = got
            starts[name] = (now, how, len(starts))
            running.append((now + dur, name, how))
            running.sort()
            soon_now = sum(1 for r in running if r[2] in ("soon", "soon-fall"))     # (every tree batch: rv1-3 F3)
            if lanes.queued(N) and how == "soon":
                assert soon_now <= 1, f"a tree batch jumped normal jobs while another runs at {now}"
        if len(running) < slots:
            assert lanes.empty() or all_in_grace(lanes, now), f"a slot idle while a job waits at {now}"
    return starts


def all_in_grace(lanes, now):
    """Every waiting job is a soon or low one inside its grace (no normal job waits; each FIFO's head, its oldest,
    queued less than grace_s ago)."""
    if lanes.queued(N) or lanes.grace_s <= 0:
        return False
    return all(now < q[0][1] + lanes.grace_s for q in (lanes._q[L], lanes._q[S]) if q)


class StartupTest(unittest.TestCase):
    def test_initial_pair_before_trees_then_normal_fairness(self):
        lanes = smallorder.StartupLanes()
        lanes.put("trees", S, 2.0)
        lanes.put("far", F, 2.0)
        self.assertIsNone(lanes.pick(2.1))
        self.assertEqual(lanes.due(2.1), 2.0 + smallorder.GRACE_S)
        for i in range(3):
            lanes.put(i, N, 2.2)
        self.assertEqual(lanes.pick(2.2), (0, N))
        self.assertEqual(lanes.pick(2.2), (1, N))
        self.assertEqual(lanes.pick(2.3), ("trees", "soon"))
        lanes.done("soon")
        self.assertEqual(lanes.pick(2.3), (2, N))
        self.assertEqual(lanes.pick(2.3), ("far", L))

    def test_no_roads_and_departure(self):
        lanes = smallorder.StartupLanes()
        lanes.put("gone", S, 0, tag=1)
        self.assertEqual(lanes.drop([1]), ["gone"])
        self.assertIsNone(lanes.due(0))
        lanes.put("trees", S, 0.1, tag=2)
        self.assertIsNone(lanes.pick(0.2))
        self.assertEqual(lanes.pick(smallorder.GRACE_S), ("trees", "soon"))
        lanes.done("soon")
        lanes.put("next", F, 0.6, tag=2)
        self.assertEqual(lanes.pick(0.6), ("next", L))


class LanesTest(unittest.TestCase):
    """T1: the fake two-slot scheduler."""

    def test_far_geotiles_after_road_jobs(self):
        """Far geotiles queued first still start after every normal job queued with them (2 slots, no aging yet)."""
        script = [(0.0, f"far{k}", F, 0.5, None) for k in range(6)]
        script += [(0.1, f"road{k}", N, 6.5, None) for k in range(8)]
        st = simulate(smallorder.Lanes(), script)
        last_road = max(st[f"road{k}"][0] for k in range(8))
        first_far = min(st[f"far{k}"][0] for k in range(6))
        # (the first 2 far geotiles start at 0.0, before any road job is queued: work-conserving)
        self.assertEqual(sorted(st[f"far{k}"][0] for k in range(6))[:2], [0.0, 0.0])
        later = sorted(st[f"far{k}"][0] for k in range(6))[2:]
        self.assertGreaterEqual(min(later), last_road)
        self.assertLess(first_far, 1.0)

    def test_low_class_fifo_shared_with_prebuilds(self):
        script = [(0.0, "busy0", N, 10.0, None), (0.0, "busy1", N, 20.0, None),
                  (1.0, "pre", L, 1.0, None), (2.0, "far", F, 1.0, None), (3.0, "road", N, 1.0, None)]
        st = simulate(smallorder.Lanes(), script)
        self.assertLess(st["road"][0], st["pre"][0])
        self.assertLessEqual(st["pre"][0], st["far"][0])

    def test_trees_soon_lane_bounded(self):
        """With a backlog of road tiles a trees batch waits at most K normal starts, never two run at once while
        normal jobs wait, and the next batch waits K more normal starts."""
        K = smallorder.SOON_EVERY
        script = [(0.0, f"road{k:03d}", N, 6.5, None) for k in range(40)]
        script += [(0.5, f"tree{k}", S, 0.5, 1) for k in range(4)]
        st = simulate(smallorder.Lanes(), script)
        order = sorted(st, key=lambda n: st[n][2])
        trees = [order.index(f"tree{k}") for k in range(4)]
        self.assertLessEqual(trees[0], 2 + K, order[:8])     # (2 roads started at 0.0, then at most K more)
        for a, b in zip(trees, trees[1:]):
            between = [n for n in order[a + 1:b] if n.startswith("road")]
            self.assertGreaterEqual(len(between), K, "one jump per K normal starts")
            self.assertLessEqual(len(between), K + 2)
        self.assertTrue(all(st[f"tree{k}"][1] == "soon" for k in range(4)))
        self.assertLess(st["tree3"][0], 60.0, "trees done in the road phase, not after it")

    def test_soon_jumps_at_once_when_no_road_queued(self):
        script = [(0.0, "road0", N, 5.0, None), (0.0, "far0", F, 6.0, None), (0.0, "far1", F, 5.0, None),
                  (1.0, "tree", S, 0.5, 1)]
        st = simulate(smallorder.Lanes(), script)
        self.assertEqual(st["tree"][0], 5.0, "the first slot released goes to the trees batch, before far1")
        self.assertGreater(st["far1"][0], st["tree"][0])

    def test_soon_falls_through_and_is_work_conserving(self):
        """Only soon jobs: both slots take them (no slot idle while a soon job waits)."""
        script = [(0.0, f"tree{k}", S, 1.0, 1) for k in range(4)]
        st = simulate(smallorder.Lanes(), script)
        self.assertEqual([st[f"tree{k}"][0] for k in range(4)], [0.0, 0.0, 1.0, 1.0])

    def test_low_jobs_drain_beside_the_soon_lane(self):
        """Normal queue empty, trees and low jobs waiting: one slot takes the trees, the other the low jobs."""
        script = [(0.0, f"tree{k}", S, 1.0, 1) for k in range(4)]
        script += [(0.0, f"far{k}", F, 1.0, None) for k in range(4)]
        st = simulate(smallorder.Lanes(), script)
        self.assertEqual(st["far0"][0], 0.0)
        self.assertEqual(st["far1"][0], 1.0)
        self.assertLess(st["far3"][0], st["tree3"][0] + 1.0)

    def test_forest_case_long_tree_batch(self):
        """A 22 s trees batch (forest tiles) holds one slot; road tiles keep the other; no second batch jumps meanwhile."""
        script = [(0.0, f"road{k:02d}", N, 2.0, None) for k in range(20)]
        script += [(0.1, "treeA", S, 22.0, 1), (0.2, "treeB", S, 22.0, 1)]
        st = simulate(smallorder.Lanes(), script)
        a, b = st["treeA"][0], st["treeB"][0]
        self.assertGreaterEqual(b, a + 22.0, "one soon batch at a time while roads wait")
        roads_during = [n for n in st if n.startswith("road") and a <= st[n][0] < a + 22.0]
        self.assertGreaterEqual(len(roads_during), 10, "the other slot kept taking road tiles")

    def test_aging_bound_under_constant_normal_stream(self):
        """A constant stream of normal jobs: a low job still starts by AGE_S (+ one slot's job), the next one after
        AGE_EVERY more normal starts, one aged job at a time."""
        X, E = smallorder.AGE_S, smallorder.AGE_EVERY
        script = [(0.0, f"far{k}", F, 0.5, None) for k in range(3)]
        script += [(0.0, f"busy{k}", N, 10.0, None) for k in range(2)]
        script += [(0.01 * k, f"road{k:04d}", N, 1.0, None) for k in range(2000)]
        st = simulate(smallorder.Lanes(), script, until=X + 200)
        self.assertIn("far0", st, "starved")
        self.assertLessEqual(st["far0"][0], X + 1.0)
        self.assertEqual(st["far0"][1], "aged")
        order = sorted(st, key=lambda n: st[n][2])
        i0, i1 = order.index("far0"), order.index("far1")
        roads = [n for n in order[i0 + 1:i1] if n.startswith("road")]
        self.assertGreaterEqual(len(roads), E)
        self.assertLessEqual(len(roads), E + 2)
        self.assertIn("far2", st)

    def test_no_aging_before_age_s(self):
        X = smallorder.AGE_S
        script = [(0.0, "far", F, 0.5, None)]
        script += [(0.0, f"road{k:04d}", N, 1.0, None) for k in range(int(4 * X))]
        st = simulate(smallorder.Lanes(), script)
        self.assertGreaterEqual(st["far"][0], X - 1.0)

    def test_teleport_drops_first_place_far_and_trees(self):
        """A second teleport: the first place's queued far geotiles and its trees batches leave the queue (their
        waiters released), prebuilds and normal jobs stay, another anchor's trees stay."""
        lanes = smallorder.Lanes()
        lanes.put("farA", F, 0.0, 1)
        lanes.put("pre", L, 0.0)
        lanes.put("treeA", S, 0.0, 1)
        lanes.put("treeB", S, 0.0, 2)
        lanes.put("roadA", N, 0.0)
        gone = lanes.drop([1])
        self.assertEqual(sorted(gone), ["farA", "treeA"])
        lanes.put("roadB", N, 1.0)
        lanes.put("farB", F, 1.0, 3)
        got = []
        while not lanes.empty():
            item, how = lanes.pick(2.0)
            got.append(item)
            lanes.done(how)
        self.assertNotIn("farA", got)
        self.assertLess(got.index("farB"), len(got))
        self.assertEqual(set(got), {"pre", "treeB", "roadA", "roadB", "farB"})
        self.assertLess(got.index("roadB"), got.index("farB"))

    def test_teleport_keeps_another_anchors_far_jobs(self):
        """F1 (BeamMP: a player on another anchor): a teleport from anchor 1 drops anchor 1's queued far geotiles
        and trees batches only; anchor 2's (and an unowned far job's) keep their place and age."""
        lanes = smallorder.Lanes()
        lanes.put("farA", F, 0.0, 1)
        lanes.put("farB", F, 0.0, 2)
        lanes.put("farX", F, 0.0, None)
        lanes.put("treeA", S, 0.0, 1)
        lanes.put("treeB", S, 0.0, 2)
        lanes.put("pre", L, 0.0)
        self.assertEqual(sorted(lanes.drop([1])), ["farA", "treeA"])
        got = []
        while not lanes.empty():
            item, how = lanes.pick(500.0)
            got.append(item)
            lanes.done(how)
        self.assertEqual(sorted(got), ["farB", "farX", "pre", "treeB"])

    def test_fallback_tree_batch_counts_as_running(self):
        """F3 (rv3's sequence): two tree batches start with no road queued (the second through the fall-through),
        roads arrive, the short batch ends and K roads start: a third batch must not jump the waiting roads while the
        fallback batch still runs."""
        script = [(0.0, "treeS", S, 2.0, 1), (0.0, "treeL", S, 22.0, 1)]
        script += [(0.5, f"road{k:02d}", N, 1.0, None) for k in range(30)]
        script += [(1.0, "treeC", S, 2.0, 1)]
        st = simulate(smallorder.Lanes(), script)
        self.assertEqual((st["treeS"][1], st["treeL"][1]), ("soon", "soon-fall"))
        self.assertGreaterEqual(st["treeC"][0], 22.0, "a second tree batch jumped roads while the fallback ran")
        self.assertEqual(st["treeC"][1], "soon")

    def test_aging_with_no_normal_job_one_worker(self):
        """F4 (--road-processes 1, trees keeping the slot busy, no normal job): an expired low head takes the slot
        before the soon lane; without normal work there is no AGE_EVERY spacing."""
        X = smallorder.AGE_S
        script = [(0.0, "far0", F, 1.0, None), (0.0, "far1", F, 1.0, None)]
        script += [(float(k), f"tree{k:03d}", S, 1.0, 1) for k in range(int(X) + 100)]
        st = simulate(smallorder.Lanes(), script, slots=1, until=X + 50)
        self.assertIn("far0", st, "the far head starved behind the trees")
        self.assertLessEqual(st["far0"][0], X + 1.0)
        self.assertIn("far1", st)
        self.assertLessEqual(st["far1"][0], X + 3.0)
        self.assertTrue(any(st[n][0] > st["far1"][0] for n in st if n.startswith("tree")), "trees go on after")

    def test_aged_far_backlog_does_not_starve_trees(self):
        """G1 (Codex round 2, rv3's replay): two slots, 48 far geotiles aged past AGE_S (6 s each), every one that
        finishes replaced by another (several BeamMP players' trackers), no road job: a trees batch queued at T+125 s
        starts at the next free slot (at most one expired far start ahead of it), not after the far backlog."""
        X = smallorder.AGE_S
        script = [(0.0, f"far{k:02d}", F, 6.0, None) for k in range(48)]
        script += [(X + 5.0, "tree", S, 2.0, 1)]
        made = iter(range(10 ** 6))

        def more(name, t):
            return [(t, f"farR{next(made)}", F, 6.0, None)] if name.startswith("far") else []
        st = simulate(smallorder.Lanes(), script, until=900.0, on_done=more)
        self.assertIn("tree", st, "the trees batch starved behind the aged far backlog")
        queued_at = X + 5.0
        after = sorted(n for n in st if st[n][0] >= queued_at and n != "tree")
        before_tree = [n for n in after if st[n][2] < st["tree"][2]]
        self.assertLessEqual(len(before_tree), 1, "at most one expired far start goes ahead of a waiting trees batch")
        self.assertLessEqual(st["tree"][0], queued_at + 6.0 + 1e-9, "within about one far job's duration")

    def test_aged_far_still_starts_beside_a_tree_stream(self):
        """G1: the far geotiles' aging bound holds while trees batches keep coming (two slots, no road job): at least
        one expired far start between two trees batches started, so the far head waits about one job more at most."""
        X = smallorder.AGE_S
        script = [(0.0, f"far{k:03d}", F, 6.0, None) for k in range(200)]
        script += [(float(k), f"tree{k:03d}", S, 6.0, 1) for k in range(400)]
        st = simulate(smallorder.Lanes(), script, until=X + 120.0)
        late = sorted((st[n][2], n) for n in st if st[n][0] >= X + 6.0)
        kinds = [n[:3] for _r, n in late]
        self.assertIn("far", kinds, "the aged far head starved behind the trees")
        for a, b in zip(kinds, kinds[1:]):
            self.assertFalse(a == b == "tre", "two trees batches in a row while an aged far job waits")

    def test_expired_low_without_normal_holds_back_an_aged_jump(self):
        """F4: an expired low job started while no normal job waited counts as the one aged job running: roads that
        arrive meanwhile are not jumped by a second aged job."""
        X = smallorder.AGE_S
        lanes = smallorder.Lanes()
        lanes.put("far0", F, 0.0)
        lanes.put("far1", F, 0.0)
        self.assertEqual(lanes.pick(X + 1.0), ("far0", "late"))
        lanes.put("road", N, X + 2.0)
        self.assertEqual(lanes.pick(X + 2.0), ("road", N))

    def test_dead_entries_skipped_without_counting(self):
        lanes = smallorder.Lanes()
        lanes.put("dead", S, 0.0, 1)
        lanes.put("tree", S, 0.0, 1)
        item, how = lanes.pick(0.0, alive=lambda it: it != "dead")
        self.assertEqual((item, how), ("tree", "soon"))
        self.assertTrue(lanes.empty())


def roads_first():
    return smallorder.roads_first_lanes()


def waits(st, script):
    """{name: (queued, started)} of the script's normal jobs."""
    return {e[1]: (e[0], st[e[1]][0]) for e in script if e[2] == N and e[1] in st}


class RoadsFirstLanesTest(unittest.TestCase):
    """tq528 D6 (BNGE_ROAD_ORDER=roads-first, the default tier's road pool): road tiles first, a trees batch (soon) or
    a low job only GRACE_S after it was queued (R1), its first jump over waiting roads after SOON_EVERY normal starts
    (R2), R3 as the small tier's (one batch over waiting roads, K normal starts between two jumps, work-conserving
    once the grace is over), low jobs as dev (no aging)."""

    def test_t1_k1_arrival_race(self):
        """T1 (K1, tq528 design sec 3): road1 queued, 3 trees batches 0.01-0.02 s later, road2-4 0.07-0.17 s later,
        4 slots: the 4 road tiles take the 4 slots at their queue time, the trees the first slot released."""
        script = [(0.00, "road1", N, 60.0, None), (0.01, "treeA", S, 35.0, 1), (0.015, "treeB", S, 65.0, 1),
                  (0.02, "treeC", S, 70.0, 1), (0.07, "road2", N, 60.0, None), (0.12, "road3", N, 60.0, None),
                  (0.17, "road4", N, 60.0, None)]
        dev = simulate(smallorder.Lanes(), script, slots=4)
        self.assertLess(max(dev[t][0] for t in ("treeA", "treeB", "treeC")), 0.03, "the race as K1 lost it")
        st = simulate(roads_first(), script, slots=4)
        for name, (q, s) in waits(st, script).items():
            self.assertEqual(s, q, f"{name} waited for a slot")
        self.assertEqual(min(st[t][0] for t in ("treeA", "treeB", "treeC")), 60.0, "trees at the first release")
        self.assertEqual(st["treeA"][1], "soon")

    def test_t2_lone_trees_batch_starts_after_grace(self):
        """T2: a trees batch (or a low job) alone with idle slots starts GRACE_S after its queue time; a road tile
        queued meanwhile starts at once."""
        G = smallorder.GRACE_S
        st = simulate(roads_first(), [(0.01, "tree", S, 1.0, 1)], slots=4)
        self.assertAlmostEqual(st["tree"][0], 0.01 + G, places=9)
        st = simulate(roads_first(), [(0.01, "pre", L, 1.0, None)], slots=4)
        self.assertAlmostEqual(st["pre"][0], 0.01 + G, places=9)
        st = simulate(roads_first(), [(0.0, "tree", S, 1.0, 1), (0.3, "road", N, 1.0, None)], slots=4)
        self.assertEqual(st["road"][0], 0.3)
        self.assertAlmostEqual(st["tree"][0], G, places=9)

    def test_t3_fifth_tile_and_jump_spacing(self):
        """T3: 4 busy road tiles, 20 more and 6 trees batches queued behind them: the 5th tile waits at most one
        extra slot release against roads only; a trees batch jumps waiting roads only with no other batch running
        and SOON_EVERY normal starts since the last jump; no batch falls through while a road waits."""
        K = smallorder.SOON_EVERY
        busy = [(0.0, f"busy{k}", N, 60.0 + k, None) for k in range(4)]
        roads = [(0.1 + 0.01 * k, f"road{k:02d}", N, 20.0, None) for k in range(20)]
        trees = [(0.05 + 0.01 * k, f"tree{k}", S, 35.0, 1) for k in range(6)]
        base = simulate(roads_first(), busy + roads, slots=4)
        st = simulate(roads_first(), busy + roads + trees, slots=4)
        releases = sorted(60.0 + k for k in range(4))
        self.assertEqual(base["road00"][0], releases[0])
        self.assertLessEqual(st["road00"][0], releases[1], "the 5th tile waited more than one extra release")
        w = waits(st, busy + roads)
        order = sorted(st, key=lambda n: st[n][2])
        jumps = [n for n in order if n.startswith("tree") and st[n][1] == "soon"
                 and any(q <= st[n][0] < s for q, s in w.values())]
        for n in order:
            if n.startswith("tree") and st[n][1] != "soon":
                self.assertFalse(any(q <= st[n][0] < s for q, s in w.values()), f"{n} fell through over a road")
        for a, b in zip(jumps, jumps[1:]):
            between = [n for n in order[order.index(a) + 1:order.index(b)] if not n.startswith("tree")]
            self.assertGreaterEqual(len(between), K, (a, b))
        for n in jumps:
            t0 = st[n][0]
            others = [m for m in st if m.startswith("tree") and m != n and st[m][0] <= t0 < st[m][0] + 35.0]
            self.assertEqual(others, [], f"{n} jumped roads while {others} ran")

    def test_t3_no_jump_before_k_normal_starts(self):
        """T3 R2: since_soon starts at 0: a trees batch queued with the first road tile jumps the waiting roads only
        after SOON_EVERY normal starts (dev: at once)."""
        script = [(0.0, "road0", N, 10.0, None), (0.0, "tree", S, 5.0, 1)]
        script += [(0.1, f"road{k}", N, 10.0, None) for k in (1, 2, 3)]
        self.assertEqual(simulate(smallorder.Lanes(), script, slots=1)["tree"][0], 0.0)
        st = simulate(roads_first(), script, slots=1)
        self.assertEqual(smallorder.SOON_EVERY, 2)
        self.assertEqual((st["tree"][0], st["tree"][1]), (20.0, "soon"))
        self.assertEqual([st[f"road{k}"][0] for k in range(4)], [0.0, 10.0, 25.0, 35.0])

    def test_t4_trees_never_starve_under_a_road_stream(self):
        """T4: roads queued faster than 4 slots take them (a backlog all the way): each trees batch still starts within
        one release after the previous one ends (one batch at a time over waiting roads), all during the stream."""
        G = smallorder.GRACE_S
        script = [(0.25 * k, f"road{k:04d}", N, 2.0, None) for k in range(800)]
        script += [(1.0, f"tree{k}", S, 10.0, 1) for k in range(5)]
        st = simulate(roads_first(), script, slots=4)
        starts = [st[f"tree{k}"][0] for k in range(5)]
        self.assertLessEqual(starts[0], 1.0 + G + 2.0)
        for a, b in zip(starts, starts[1:]):
            self.assertLessEqual(b, a + 10.0 + 2.0 + 1e-9)
        self.assertLess(starts[-1], 200.0, "trees after the road stream")
        self.assertTrue(all(st[f"tree{k}"][1] == "soon" for k in range(5)))

    def test_t5_low_jobs_as_dev(self):
        """T5: a low job (stale prebuild, the revisit fast lane) never starts while a normal job waits, even after
        1000 s (no aging: age_s inf), and never as an aged or late start."""
        script = [(0.0, "pre", L, 1.0, None)]
        script += [(0.5 * k, f"road{k:04d}", N, 2.0, None) for k in range(2000)]
        st = simulate(roads_first(), script, slots=2)
        last_road = max(st[n][0] for n in st if n.startswith("road"))
        self.assertGreater(st["pre"][0], 1000.0)
        self.assertGreaterEqual(st["pre"][0], last_road)
        self.assertEqual(st["pre"][1], L)

    def test_t10_trees_never_starve_an_older_low_job(self):
        """T10 (Codex D6 r1 P2): 4 slots start normal jobs of 1, 10, 10, 10 s; a stale prebuild (low) queued at 0.01 s,
        a 10 s trees batch at 0.1 s; every 10 s 3 more normal jobs refill the slots and another trees batch is queued.
        Dev's SlotPool (trees and prebuilds one FIFO after the normal jobs) starts the prebuild at 1 s; roads-first
        lets at most one trees batch start over it (no normal job waiting), then the prebuild goes next. The normal
        jobs still take their slots at their queue time (normal over everything)."""
        script = [(0.0, "n0_0", N, 1.0, None)] + [(0.0, f"n0_{j}", N, 10.0, None) for j in (1, 2, 3)]
        script += [(0.01, "pre", L, 1.0, None), (0.1, "tree000", S, 10.0, 1)]
        for k in range(1, 101):
            script += [(10.0 * k, f"n{k}_{j}", N, 10.0, None) for j in (1, 2, 3)]
            script.append((10.0 * k + 0.1, f"tree{k:03d}", S, 10.0, 1))
        dev = [(t, n, L if lane == S else lane, d, tag) for t, n, lane, d, tag in script]
        self.assertEqual(simulate(smallorder.Lanes(age_s=float("inf")), dev, slots=4)["pre"][0], 1.0)
        st = simulate(roads_first(), script, slots=4)
        self.assertLessEqual(st["pre"][0], 1.0 + 10.0, "the prebuild waited more than one trees batch")
        self.assertEqual(st["pre"][1], L)
        for name, (q, s) in waits(st, script).items():
            self.assertEqual(s, q, f"{name} waited for a slot")
        self.assertEqual(st["tree000"][0], 1.0, "the first trees batch still ahead of the prebuild")

    def t10_cancel_script(self, cycles):
        """T10's script, plus in each of the first `cycles` cycles a normal job queued at 10 k + 0.2 s (every slot
        busy) and cancelled at 10 k + 0.5 s, before the trees batch running then ends (Codex D6 r2 P2)."""
        script = [(0.0, "n0_0", N, 1.0, None)] + [(0.0, f"n0_{j}", N, 10.0, None) for j in (1, 2, 3)]
        script += [(0.01, "pre", L, 1.0, None), (0.1, "tree000", S, 10.0, 1)]
        for k in range(1, 101):
            script += [(10.0 * k, f"n{k}_{j}", N, 10.0, None) for j in (1, 2, 3)]
            script.append((10.0 * k + 0.1, f"tree{k:03d}", S, 10.0, 1))
            if k <= cycles:
                script += [(10.0 * k + 0.2, f"c{k:03d}", N, 10.0, None),
                           (10.0 * k + 0.5, f"c{k:03d}", "cancel", 0.0, None)]
        return script

    def test_t10_cancelled_normal_does_not_suppress_the_low_turn(self):
        """T10, cancellation variant (Codex D6 r2 P2): a normal job queued at 10.2 s and cancelled at 10.5 s, before
        tree000 ends at 11 s. Its dead entry is no normal job waiting: the prebuild still starts at 11 s (one trees
        batch over it), how LOW; the cancelled job never starts; every live normal job at its queue time. Before: the
        dead head counted as a waiting road, tree001 went at 11 s and the prebuild at 21 s."""
        script = self.t10_cancel_script(1)
        st = simulate(roads_first(), script, slots=4)
        self.assertEqual(st["pre"][:2], (11.0, L), "a cancelled normal job held off the low turn")
        self.assertNotIn("c001", st)
        self.assertEqual(st["tree000"][0], 1.0)
        for name, (q, s) in waits(st, script).items():
            self.assertEqual(s, q, f"{name} waited for a slot")

    def test_t10_cancelled_normal_every_cycle(self):
        """The same with a cancelled normal job in each of the 100 cycles (before: the prebuild at 1010 s)."""
        script = self.t10_cancel_script(100)
        st = simulate(roads_first(), script, slots=4)
        self.assertEqual(st["pre"][:2], (11.0, L), "cancelled normal jobs starved the prebuild")
        self.assertFalse([n for n in st if n.startswith("c")], "a cancelled job started")
        for name, (q, s) in waits(st, script).items():
            self.assertEqual(s, q, f"{name} waited for a slot")

    def test_dead_soon_and_low_heads(self):
        """Cancelled heads in the soon and low lanes: popped when their lane is chosen (alive false), as before; a
        dead soon or low head starts nothing and the live job behind it goes in its place."""
        G = smallorder.GRACE_S
        dead = {"treeX", "preX"}      # (each lane's head)
        lanes = roads_first()
        lanes.dead = lambda it: it in dead
        for name, lane in (("treeX", S), ("tree", S), ("preX", L), ("pre", L)):
            lanes.put(name, lane, 0.0, 1 if lane == S else None)
        seen = []
        alive = lambda it: seen.append(it) or it not in dead     # noqa: E731
        self.assertEqual(lanes.pick(G, alive), ("tree", "soon"))
        self.assertEqual(seen, ["treeX", "tree"])
        self.assertEqual(lanes.pick(G, alive), ("pre", L))
        self.assertEqual(seen, ["treeX", "tree", "preX", "pre"])
        self.assertTrue(lanes.empty())

    def test_dead_normal_head_notified_once_live_one_kept(self):
        """A dead normal head is taken out through alive (notified: set_running_or_notify_cancel in the pool) before
        the rules are read, once; a live normal job behind it still counts as waiting (a soon job does not jump it
        before SOON_EVERY normal starts)."""
        G = smallorder.GRACE_S
        lanes = roads_first()
        lanes.dead = lambda it: it == "roadX"
        lanes.put("tree", S, 0.0, 1)
        lanes.put("roadX", N, 0.1)
        lanes.put("road", N, 0.2)
        seen = []
        alive = lambda it: seen.append(it) or it != "roadX"     # noqa: E731
        self.assertEqual(lanes.pick(G, alive), ("road", N))
        self.assertEqual(seen, ["roadX", "road"])
        self.assertEqual(lanes.pick(G, alive), ("tree", "soon"))
        self.assertEqual(seen, ["roadX", "road", "tree"])

    def test_t6_cancel_during_grace(self):
        """T6: a trees batch cancelled inside its grace is never started nor counted (dropped when due); a teleport
        drops a left anchor's batches queued in grace."""
        G = smallorder.GRACE_S
        lanes = roads_first()
        lanes.put("dead", S, 0.0, 1)
        seen = []
        self.assertIsNone(lanes.pick(G / 2, alive=lambda it: seen.append(it) or False))
        self.assertEqual(seen, [], "looked at inside its grace")
        self.assertEqual(lanes.due(G / 2), G)
        self.assertIsNone(lanes.pick(G, alive=lambda it: seen.append(it) or False))
        self.assertEqual((seen, lanes.empty(), lanes.running["soon"]), (["dead"], True, 0))
        lanes.put("treeA", S, 1.0, 5)
        lanes.put("treeB", S, 1.0, 6)
        self.assertEqual(lanes.drop([5]), ["treeA"])
        self.assertEqual(lanes.pick(1.0 + G), ("treeB", "soon"))

    def test_due(self):
        """T7 (lanes): due(now): when the first job inside its grace becomes eligible; None when none is."""
        G = smallorder.GRACE_S
        lanes = roads_first()
        self.assertIsNone(lanes.due(0.0))
        lanes.put("tree", S, 0.0, 1)
        lanes.put("pre", L, 0.2)
        self.assertEqual(lanes.due(0.1), G)
        lanes.put("road", N, 0.1)
        self.assertEqual(lanes.pick(0.1), ("road", N))
        self.assertEqual(lanes.due(G), 0.2 + G)
        self.assertEqual(lanes.pick(G), ("tree", "soon"))
        self.assertIsNone(lanes.pick(G))
        self.assertEqual(lanes.pick(0.2 + G), ("pre", L))
        self.assertIsNone(lanes.due(1.0))
        self.assertIsNone(smallorder.Lanes().due(0.0), "the small tier's lanes: no grace")

    def test_small_tier_lanes_unchanged(self):
        """T8 (lanes): the small tier's Lanes() keep dev's settings (no grace, the first jump at once, aging)."""
        lanes = smallorder.Lanes()
        self.assertEqual((lanes.grace_s, lanes.since_soon, lanes.age_s), (0.0, smallorder.SOON_EVERY, smallorder.AGE_S))
        rf = roads_first()
        self.assertEqual((rf.grace_s, rf.since_soon, rf.age_s), (smallorder.GRACE_S, 0, float("inf")))
        self.assertEqual(smallorder.GRACE_S, 0.5)


class FakeSlot:
    """pools.RespawningPool's part a SlotPool slot uses: submit runs the job on a thread, its future returned."""

    def __init__(self, *a, **k):
        self.cpu = SimpleNamespace(every=1.0)
        self.respawns = self.rotations = 0

    def submit(self, fn, *args, **kwargs):
        f = concurrent.futures.Future()

        def run():
            try:
                f.set_result(fn(*args, **kwargs))
            except BaseException as e:
                f.set_exception(e)
        threading.Thread(target=run, daemon=True).start()
        return f

    def shutdown(self, wait=True, cancel_futures=False):
        pass


class ClassedPoolTest(unittest.TestCase):
    """ClassedSlotPool (fake slot processes): the classes in its real loops, results and exceptions to the futures,
    a teleport's drop cancels the queued jobs (their waiters released), shutdown drains."""

    def make(self, n=1):
        with unittest.mock.patch.object(pools, "RespawningPool", FakeSlot):
            p = smallorder.ClassedSlotPool(None, "test", n)
        self.addCleanup(p.shutdown, wait=True, cancel_futures=True)
        return p

    def test_order_and_results(self):
        p = self.make(1)
        gate = threading.Event()
        got = []
        first = p.submit(gate.wait, 30)
        while not first.running():
            threading.Event().wait(0.01)
        far = p.submit_far(None, lambda: got.append("far") or "far")
        tree = p.submit_soon_lazy(lambda x: got.append("tree") or x, lambda: ((7,), {}), tag=1)
        pre = p.submit_low_lazy(lambda: got.append("pre") or "pre", lambda: ((), {}))
        road = p.submit(lambda: got.append("road") or "road")
        bad = p.submit(divmod, 1, 0)
        gate.set()
        self.assertEqual([f.result(timeout=30) for f in (first, road, tree, far, pre)], [True, "road", 7, "far", "pre"])
        with self.assertRaises(ZeroDivisionError):
            bad.result(timeout=30)
        self.assertEqual(got, ["tree", "road", "far", "pre"])
        self.assertEqual(p.inflight, 0)

    def test_place_left_cancels_queued(self):
        p = self.make(1)
        gate = threading.Event()
        first = p.submit(gate.wait, 30)
        while not first.running():
            threading.Event().wait(0.01)
        far = p.submit_far(5, abs, -1)
        tree_old = p.submit_soon_lazy(abs, lambda: ((-2,), {}), tag=5)
        tree_other = p.submit_soon_lazy(abs, lambda: ((-3,), {}), tag=6)
        pre = p.submit_low(abs, -4)
        far_other = p.submit_far(6, abs, -5)
        self.assertEqual(p.place_left([5]), 2)
        self.assertTrue(far.cancelled() and tree_old.cancelled())
        gate.set()
        self.assertEqual((tree_other.result(timeout=30), pre.result(timeout=30), far_other.result(timeout=30)),
                         (3, 4, 5))
        self.assertEqual(p.inflight, 0)

    def test_late_submit_after_place_left_is_cancelled(self):
        """F2: a tracker thread that captured anchor 5 before the teleport and submits after place_left([5]) gets a
        cancelled future (its waiter returns None); other anchors' and unowned jobs run; place_back (the teleport
        rolled back) makes anchor 5's submits run again."""
        p = self.make(1)
        p.place_left([5])
        late_far = p.submit_far(5, abs, -1)
        late_tree = p.submit_soon_lazy(abs, lambda: ((-2,), {}), tag=5)
        self.assertTrue(late_far.cancelled() and late_tree.cancelled())
        with self.assertRaises(concurrent.futures.CancelledError):
            pools.result_running(late_tree, None, [])
        other, unowned = p.submit_far(6, abs, -3), p.submit_far(None, abs, -4)
        self.assertEqual((other.result(timeout=30), unowned.result(timeout=30)), (3, 4))
        p.place_back([5])
        self.assertEqual(p.submit_far(5, abs, -5).result(timeout=30), 5)
        self.assertEqual(p.inflight, 0)

    def test_shutdown_cancel_futures_drains_every_lane(self):
        p = self.make(1)
        gate = threading.Event()
        first = p.submit(gate.wait, 30)
        while not first.running():
            threading.Event().wait(0.01)
        q = [p.submit_far(None, abs, -1), p.submit_soon_lazy(abs, lambda: ((-2,), {}), tag=1), p.submit_low(abs, -3),
             p.submit(abs, -4)]
        gate.set()
        p.shutdown(wait=True, cancel_futures=True)
        self.assertTrue(all(f.cancelled() or f.done() for f in q))
        with self.assertRaises(RuntimeError):
            p.submit(abs, 1)


class RoadsFirstPoolTest(unittest.TestCase):
    """T6/T7: smallorder.RoadsFirstSlotPool (fake slot processes, a fake clock): a slot's loop waits for a job in
    grace with a timeout (due), no submit needed to wake it; a cancel or a teleport inside the grace never runs the
    job; shutdown drains or runs what waits in grace."""

    def make(self, clock=None, n=1):
        kw = {} if clock is None else {"clock": clock}
        with unittest.mock.patch.object(pools, "RespawningPool", FakeSlot):
            p = smallorder.RoadsFirstSlotPool(None, "test", n, **kw)
        self.addCleanup(p.shutdown, wait=True, cancel_futures=True)
        return p

    def test_t7_loop_wakes_at_due_without_a_submit(self):
        t = [0.0]
        p = self.make(lambda: t[0])
        fut = p.submit_soon_lazy(lambda x: x, lambda: ((7,), {}), tag=1)
        threading.Event().wait(0.3)
        self.assertFalse(fut.running() or fut.done(), "started inside its grace")
        t[0] = 1.0                      # (no submit, no notify: the loop's own timed wait sees it)
        self.assertEqual(fut.result(timeout=10), 7)
        self.assertEqual(p.inflight, 0)

    def test_t7_real_clock_grace(self):
        import time
        p = self.make()
        t0 = time.monotonic()
        fut = p.submit_soon_lazy(lambda: time.monotonic(), lambda: ((), {}), tag=1)
        started = fut.result(timeout=10)
        self.assertGreaterEqual(started - t0, smallorder.GRACE_S - 0.02)
        self.assertLess(started - t0, smallorder.GRACE_S + 5.0)
        self.assertEqual(p.submit(abs, -3).result(timeout=10), 3, "a road tile at once")

    def test_t6_cancel_during_grace_never_runs(self):
        t = [0.0]
        p = self.make(lambda: t[0])
        made = []
        fut = p.submit_soon_lazy(abs, lambda: made.append(1) or ((-1,), {}), tag=1)
        self.assertTrue(fut.cancel())
        self.assertEqual(p.inflight, 0)
        t[0] = 1.0
        self.assertEqual(p.submit(abs, -2).result(timeout=10), 2)
        for _ in range(200):
            with p._queue_cv:
                if p.lanes.empty():
                    break
            threading.Event().wait(0.02)
        self.assertTrue(p.lanes.empty())
        self.assertEqual((made, p.inflight), ([], 0))

    def test_t6_place_left_drops_trees_in_grace(self):
        t = [0.0]
        p = self.make(lambda: t[0])
        made = []
        old = p.submit_soon_lazy(abs, lambda: made.append(5) or ((-1,), {}), tag=5)
        other = p.submit_soon_lazy(abs, lambda: made.append(6) or ((-2,), {}), tag=6)
        pre = p.submit_low(abs, -3)
        self.assertEqual(p.place_left([5]), 1)
        self.assertTrue(old.cancelled())
        self.assertTrue(p.submit_soon_lazy(abs, lambda: ((-4,), {}), tag=5).cancelled(), "a late submit")
        t[0] = 1.0
        self.assertEqual((other.result(timeout=10), pre.result(timeout=10)), (2, 3))
        self.assertEqual((made, p.inflight), ([6], 0))

    def test_t7_shutdown_cancel_futures_drains_grace(self):
        t = [0.0]
        p = self.make(lambda: t[0])
        q = [p.submit_soon_lazy(abs, lambda: ((-1,), {}), tag=1), p.submit_low(abs, -2)]
        p.shutdown(wait=True, cancel_futures=True)
        self.assertTrue(all(f.cancelled() for f in q))
        self.assertEqual(p.inflight, 0)

    def test_t7_shutdown_runs_the_jobs_in_grace(self):
        """shutdown(cancel_futures=False), as an executor's: the queued jobs run, those in grace too (the clock frozen
        inside it: no new job can go ahead of them any more)."""
        t = [0.0]
        p = self.make(lambda: t[0])
        q = [p.submit_soon_lazy(abs, lambda: ((-1,), {}), tag=1), p.submit_low(abs, -2)]
        p.shutdown(wait=True)
        self.assertEqual([f.result(timeout=0) for f in q], [1, 2])

    def test_t10_pool_trees_never_starve_an_older_low_job(self):
        """T10 in the real dispatch loops (4 fake slots, a fake clock): T10's pattern for 5 cycles: the prebuild
        starts after at most one trees batch (before: never while the cycles go on)."""
        self.t10_pool(cancel=False)

    def test_t10_pool_cancelled_normal_does_not_suppress_the_low_turn(self):
        """T10's cancellation variant in the real dispatch loops (Codex D6 r2 P2): each cycle a road tile submitted at
        10 k + 0.2 s (every slot busy) is cancelled (earthd's abandon: fut.cancel() in pools.result_running) before
        the running trees batch ends. The prebuild still goes right after tree0 (before: never in 5 cycles); the
        cancelled jobs never run, their futures cancelled; nothing left in flight."""
        self.t10_pool(cancel=True)

    def t10_pool(self, cancel):
        t = [0.0]
        p = self.make(lambda: t[0], n=4)
        lock, started, gates = threading.Lock(), [], {}

        def job(name):
            with lock:
                started.append(name)
            gates[name].wait(30)
            return name

        def until(name):
            for _ in range(1000):
                with lock:
                    if name in started:
                        return
                threading.Event().wait(0.01)
            self.fail(f"{name} never started: {started}")

        def add(name, submit, *a, **k):
            gates[name] = threading.Event()
            return submit(*a, **k)

        def cleanup():
            for g in list(gates.values()):
                g.set()
        self.addCleanup(cleanup)        # (before the pool's shutdown: cleanups run last in, first out)
        dead = []
        for j in range(4):
            add(f"n0_{j}", p.submit, job, f"n0_{j}")
        for j in range(4):
            until(f"n0_{j}")
        t[0] = 0.01
        add("pre", p.submit_low, job, "pre")
        gates["pre"].set()              # (the prebuild returns at once)
        t[0] = 0.1
        add("tree0", p.submit_soon_lazy, job, lambda: (("tree0",), {}), tag=1)
        t[0] = 1.0
        gates["n0_0"].set()
        until("tree0")
        for k in range(1, 6):
            t[0] = 10.0 * k
            for j in (1, 2, 3):         # (queued first: the freed slots take them, normal over everything)
                add(f"n{k}_{j}", p.submit, job, f"n{k}_{j}")
            for j in (1, 2, 3):
                gates[f"n{k - 1}_{j}"].set()
            for j in (1, 2, 3):
                until(f"n{k}_{j}")
            t[0] = 10.0 * k + 0.1
            add(f"tree{k}", p.submit_soon_lazy, job, lambda k=k: ((f"tree{k}",), {}), tag=1)
            if cancel:
                t[0] = 10.0 * k + 0.2
                dead.append(add(f"c{k}", p.submit, job, f"c{k}"))
                t[0] = 10.0 * k + 0.5
                self.assertTrue(dead[-1].cancel(), "every slot busy: the road tile still queued")
            t[0] = 10.0 * k + 1.0
            gates[f"tree{k - 1}"].set()
            until(f"tree{k}")
        with lock:
            order = list(started)
        self.assertIn("pre", order, "the prebuild starved behind 5 trees batches")
        self.assertLess(order.index("tree0"), order.index("pre"), order)
        self.assertLess(order.index("pre"), order.index("tree1"), order)
        if cancel:
            self.assertFalse([n for n in order if n.startswith("c")], order)
            self.assertTrue(all(f.cancelled() for f in dead))
            with p._queue_cv:
                self.assertFalse(p.lanes.queued(N), "a cancelled road tile still queued after the next starts")

    def test_t8_no_far_lane(self):
        """T8: submit_far is None on the roads-first pool (earthd.build_far_geo falls back to submit, as dev)."""
        self.assertIsNone(getattr(smallorder.RoadsFirstSlotPool, "submit_far", 0))
        self.assertIsNone(getattr(self.make(), "submit_far", 0))
        pool = FarStub(("submit", "submit_low", "submit_low_lazy"))
        pool.submit_far = None
        earthd.Server.build_far_geo(far_server(pool), "bldfar", 3, 4, owner=9)
        self.assertEqual(pool.calls, [("submit", blockworker.far_geo, ("bldfar", 3, 4, 13, "/o", "/v", "lamps"), {})])


class FarStub:
    """A pool's submits recorded (the call each one made), the job not run: a done future of None."""

    def __init__(self, names):
        self.calls = []
        for n in names:
            setattr(self, n, self._rec(n))

    def _rec(self, name):
        def call(fn, *args, **kwargs):
            self.calls.append((name, fn, args, kwargs))
            f = concurrent.futures.Future()
            f.set_result(None)
            return f
        return call


def done_future(v=None):
    f = concurrent.futures.Future()
    f.set_result(v)
    return f


def far_server(pool):
    return SimpleNamespace(far_bld_pool=pool, mapdata=object(), out_dir="/o", vfs_dir="/v",
                           geo_rules=lambda gx, gy, z: (True, False, 0, "lamps", "xx", 13))


class CallSitesTest(unittest.TestCase):
    """T2: the default layout and every non-classed route make the same submits as before; the classed pool gets the
    same function and arguments in its own lanes."""

    @unittest.mock.patch.object(earthd.staging, "ADAPTIVE", True)
    def test_missing_far_elevation_waits_only_on_that_request(self):
        pool = FarStub(("submit",))
        server = far_server(pool)
        server.FAR_GEO_KEPT = earthd.Server.FAR_GEO_KEPT
        failed = concurrent.futures.Future()
        failed.set_exception(earthd.demmod.DemUnavailable("height"))
        ready = ("/v/bridge.json", 1, (0., 0.), 0., {})
        pool.submit = unittest.mock.Mock(return_value=failed)

        def request(owner=9, kind="brfar", gx=3):
            return earthd.Server.build_far_geo(server, kind, gx, 4, owner=owner)

        with unittest.mock.patch.object(earthd.time, "monotonic", return_value=10.) as clock:
            with self.assertRaises(earthd.demmod.DemUnavailable):
                request()
            clock.return_value = 10.99
            self.assertIsNone(request())
            pool.submit.assert_called_once()
            pool.submit.return_value = done_future()
            request(owner=10)
            request(kind="bldsky")
            request(gx=4)
            self.assertEqual(pool.submit.call_count, 4)
            clock.return_value = 11.
            pool.submit.return_value = failed
            with self.assertRaises(earthd.demmod.DemUnavailable):
                request()
            clock.return_value = 12.9
            self.assertIsNone(request())
            self.assertEqual(pool.submit.call_count, 5)
            clock.return_value = 13.
            pool.submit.return_value = done_future(ready)
            self.assertEqual(request(), ready)
            self.assertEqual(server._far_geo_retry, {})
            self.assertEqual(pool.submit.call_count, 6)

    def test_no_far_delay_for_ordinary_miss_or_disabled_mode(self):
        pool = FarStub(("submit",))
        server = far_server(pool)
        for enabled, exc in ((False, earthd.demmod.DemUnavailable()), (True, OSError())):
            failed = concurrent.futures.Future()
            failed.set_exception(exc)
            pool.submit = unittest.mock.Mock(side_effect=[failed, done_future(), done_future()])
            with unittest.mock.patch.object(earthd.staging, "ADAPTIVE", enabled):
                with self.assertRaises(type(exc)):
                    earthd.Server.build_far_geo(server, "bldsky", 3, 4)
                for _ in range(2):
                    self.assertIsNone(earthd.Server.build_far_geo(server, "bldsky", 3, 4))
                self.assertEqual(pool.submit.call_count, 3)

    def test_far_geo_default_route_unchanged(self):
        for names in (("submit", "submit_low", "submit_low_lazy"), ("submit",)):     # (SlotPool / RespawningPool)
            pool = FarStub(names)
            earthd.Server.build_far_geo(far_server(pool), "bldfar", 3, 4)
            self.assertEqual(pool.calls, [("submit", blockworker.far_geo, ("bldfar", 3, 4, 13, "/o", "/v", "lamps"),
                                           {})])

    def test_far_geo_classed_route_same_args(self):
        """The classed pool gets the requesting anchor as queue metadata (submit_far's first argument), the worker the
        same function and arguments as before (the tag in neither)."""
        pool = FarStub(("submit", "submit_low", "submit_low_lazy", "submit_soon_lazy"))
        pool.submit_far = lambda tag, fn, *a, **k: pool.calls.append(("submit_far", tag, fn, a, k)) or done_future()
        earthd.Server.build_far_geo(far_server(pool), "bldsky", 3, 4, owner=9)
        earthd.Server.build_far_geo(far_server(pool), "bldsky", 5, 6)
        self.assertEqual(pool.calls, [
            ("submit_far", 9, blockworker.far_geo, ("bldsky", 3, 4, 13, "/o", "/v", "lamps"), {}),
            ("submit_far", None, blockworker.far_geo, ("bldsky", 5, 6, 13, "/o", "/v", "lamps"), {})])

    def test_far_geo_default_route_ignores_owner(self):
        pool = FarStub(("submit", "submit_low", "submit_low_lazy"))
        earthd.Server.build_far_geo(far_server(pool), "bldfar", 3, 4, owner=9)
        self.assertEqual(pool.calls, [("submit", blockworker.far_geo, ("bldfar", 3, 4, 13, "/o", "/v", "lamps"), {})])

    def test_far_builder_captures_the_pose_anchor(self):
        """F1/F2: the far tracker's builder (made per pose, earthfast pose.rs) carries the pose's anchor, read when it
        is made, not when the tracker's thread runs (after a teleport that would be the new place's)."""
        calls = []
        s = SimpleNamespace(build_far_geo=lambda kind, gx, gy, owner=None: calls.append((kind, gx, gy, owner)))
        conn = SimpleNamespace(s=s, active=7)
        b = earthd.Connection.build_far_geo(conn, "bldfar")
        conn.active = 8
        b(3, 4)
        self.assertEqual(calls, [("bldfar", 3, 4, 7)])

    def test_late_tree_thread_keeps_captured_anchor(self):
        """G2 (Codex round 2): the trees tracker's builder is read per pose (earthfast pose.rs: conn.getattr(
        "build_veg_geo")) and carries that pose's anchor: a tracker thread that runs after the commit to another anchor
        still builds (and is queued) as the pose's anchor, not the destination's."""
        calls = []
        s = SimpleNamespace(build_veg_geo=lambda gx, gy, flat=False, aid=None: calls.append((gx, gy, flat, aid)),
                            road_pool=SimpleNamespace(submit_soon_lazy=lambda *a, **k: None))   # (classed: H1)
        conn = self.tree_conn(s)
        build = getattr(conn, "build_veg_geo")      # (what pose.rs hands the tracker at the pose)
        conn.active = 8                             # (the teleport committed before the tracker's thread ran)
        build(3, 4)
        self.assertEqual(calls, [(3, 4, True, 7)])

    @staticmethod
    def tree_conn(s):
        Conn = type("Conn", (), {k: earthd.Connection.__dict__[k] for k in ("build_veg_geo", "build_veg_geo_at_run")
                                 if k in earthd.Connection.__dict__})
        conn = Conn()
        conn.s, conn.active, conn.veg_flat = s, 7, True
        return conn

    def test_unclassed_tree_thread_reads_the_anchor_when_it_runs(self):
        """H1 (Codex round 3): every route but the classed road processes (desktop, lean, BNGE_ROAD_SLOTS=off,
        RespawningPool, no road pool, the Rust host's getattr) gets the pre-slice builder: a bound method of the
        connection that reads the active anchor when the tracker's thread runs (dev 2d04dce66: Connection.build_veg_geo
        (gx, gy) -> Server.build_veg_geo(gx, gy, flat=veg_flat, aid=self.active)), so a rebase between the pose and the
        thread builds at the anchor active then, as before."""
        for pool in (None, SimpleNamespace(submit=None, submit_low=None, submit_low_lazy=None),
                     SimpleNamespace(submit=None)):
            calls = []
            s = SimpleNamespace(build_veg_geo=lambda gx, gy, flat=False, aid=None: calls.append((gx, gy, flat, aid)),
                                road_pool=pool)
            conn = self.tree_conn(s)
            build = getattr(conn, "build_veg_geo")
            self.assertIs(getattr(build, "__self__", None), conn, "not a bound method of the connection")
            conn.active = 8                         # (a rebase committed before the tracker's thread ran)
            build(3, 4)
            self.assertEqual(calls, [(3, 4, True, 8)], pool)

    def veg_server(self, pool, anchors):
        s = SimpleNamespace(veg=object(), anchors=anchors, road_pool=pool, mapdata=object(), _veg_jobs={},
                            _veg_job_lock=threading.Lock(), out_dir="/o", vfs_dir="/v")
        s._veg_geo_job = lambda *a: earthd.Server._veg_geo_job(s, *a)
        return s

    def test_tree_thread_of_a_pruned_anchor_builds_nothing(self):
        """G2: a tracker thread that captured anchor 7, which was pruned while it waited (urgency.wait_turn): on the
        classed road processes it returns None, never building under the newest anchor's tag."""
        calls = []
        pool = SimpleNamespace(submit=None, submit_low=None, submit_low_lazy=None,
                               submit_soon_lazy=lambda fn, mk, tag=None: calls.append(tag) or done_future([None]))
        s = self.veg_server(pool, {8: SimpleNamespace(id=8, lat=1.0, lon=2.0, zooms={0: 15})})
        with unittest.mock.patch.object(earthd.Server, "stale_of", lambda *a, **k: None):
            self.assertIsNone(earthd.Server.build_veg_geo(s, 3, 4, aid=7))
        self.assertEqual(calls, [], "submitted under another anchor's tag")

    def test_tree_thread_looks_its_anchor_up_once(self):
        """H2 (Codex round 3): pruning that removes the captured anchor 7 right after a first read of the anchors
        (between a membership check and the lookup) never puts the build under the newest anchor 8's tag on the
        classed road processes: one lookup, the build under 7's tag or None."""
        calls = []
        pool = SimpleNamespace(submit=None, submit_low=None, submit_low_lazy=None,
                               submit_soon_lazy=lambda fn, mk, tag=None: calls.append(tag) or done_future([None]))

        class PrunedAfterFirstRead(dict):
            def _prune(self):
                dict.pop(self, 7, None)

            def __contains__(self, k):
                r = dict.__contains__(self, k)
                self._prune()
                return r

            def get(self, k, d=None):
                r = dict.get(self, k, d)
                self._prune()
                return r

            def __getitem__(self, k):
                r = dict.__getitem__(self, k)
                self._prune()
                return r
        anchors = PrunedAfterFirstRead({7: SimpleNamespace(id=7, lat=1.0, lon=2.0, zooms={0: 15}),
                                        8: SimpleNamespace(id=8, lat=1.0, lon=2.0, zooms={0: 15})})
        s = self.veg_server(pool, anchors)
        with unittest.mock.patch.object(earthd.Server, "stale_of", lambda *a, **k: None):
            earthd.Server.build_veg_geo(s, 3, 4, aid=7)
        self.assertNotIn(8, calls, "built under the newest anchor's tag")

    def test_unclassed_tree_lookup_falls_back_as_before(self):
        """H2 keeps every other route as before: a pruned anchor id falls back to the newest anchor (dev 2d04dce66)."""
        seen = []
        s = SimpleNamespace(veg=object(), anchors={8: SimpleNamespace(id=8, zooms={0: 15})},
                            road_pool=SimpleNamespace(submit=None, submit_low=None, submit_low_lazy=None),
                            mapdata=object())
        s._veg_geo_job = lambda anchor, *a: seen.append(anchor.id) or (done_future(["x"]), 0)
        self.assertEqual(earthd.Server.build_veg_geo(s, 3, 4, aid=7), "x")
        self.assertEqual(seen, [8])

    def test_tree_thread_of_a_left_anchor_gets_cancelled(self):
        """G2 end to end (the real classed pool): a tracker thread for anchor 7 that submits after a teleport left 7
        gets None (its batch cancelled at admission), even though anchor 8 is now the newest."""
        with unittest.mock.patch.object(pools, "RespawningPool", FakeSlot):
            p = smallorder.ClassedSlotPool(None, "test", 1)
        self.addCleanup(p.shutdown, wait=True, cancel_futures=True)
        p.place_left([7])
        s = self.veg_server(p, {7: SimpleNamespace(id=7, lat=1.0, lon=2.0, zooms={0: 15}),
                                8: SimpleNamespace(id=8, lat=1.0, lon=2.0, zooms={0: 15})})
        with unittest.mock.patch.object(earthd.Server, "stale_of", lambda *a, **k: None):
            self.assertIsNone(earthd.Server.build_veg_geo(s, 3, 4, aid=7))
        self.assertEqual(s._veg_jobs, {})

    def test_far_geo_dropped_returns_none(self):
        """A teleport dropped the job (cancelled): the tracker's thread gets None (asked again on a later pose), its
        cap freed."""
        pool = FarStub(("submit", "submit_far"))

        def cancelled(fn, *a, **k):
            f = concurrent.futures.Future()
            f.cancel()
            return f
        pool.submit_far = cancelled
        s = far_server(pool)
        self.assertIsNone(earthd.Server.build_far_geo(s, "bldfar", 3, 4))
        self.assertNotIn(("bldfar", 3, 4), s.__dict__.get("_far_geo_done", {}))

    def veg(self, pool):
        s = SimpleNamespace(road_pool=pool, _veg_jobs={}, _veg_job_lock=threading.Lock(), out_dir="/o", vfs_dir="/v")
        return earthd.Server._veg_geo_job(s, SimpleNamespace(id=3, lat=1.0, lon=2.0), 15, 5, 6, False)

    def test_trees_default_route_unchanged(self):
        calls = []
        plain = SimpleNamespace(submit=None, submit_low=None,
                                submit_low_lazy=lambda fn, mk: calls.append(("submit_low_lazy", fn, mk))
                                or concurrent.futures.Future())
        self.veg(plain)
        self.assertEqual(calls[0][:2], ("submit_low_lazy", blockworker.veg_geo_many))
        # (made at handover, outside the batch's lock)
        self.assertEqual(calls[0][2](), ((3, 1.0, 2.0, 15, [(5, 6)], "/o", "/v", False), {}))

    def test_trees_classed_route_same_args(self):
        calls = []
        classed = SimpleNamespace(
            submit=None, submit_low=None, submit_low_lazy=None,
            submit_soon_lazy=lambda fn, mk, tag=None: calls.append(("soon", fn, tag)) or (
                calls.append(mk) or concurrent.futures.Future()))
        self.veg(classed)
        self.assertEqual(calls[0], ("soon", blockworker.veg_geo_many, 3))
        # (made at handover: the tile joined after the submit)
        self.assertEqual(calls[1](), ((3, 1.0, 2.0, 15, [(5, 6)], "/o", "/v", False), {}))

    def test_trees_cancelled_at_submit_not_kept_for_joins(self):
        """A late submit for a left anchor comes back cancelled (smallorder place_left): no _veg_jobs record kept."""
        def soon(fn, mk, tag=None):
            f = concurrent.futures.Future()
            f.cancel()
            return f
        classed = SimpleNamespace(submit=None, submit_low=None, submit_low_lazy=None, submit_soon_lazy=soon)
        s = SimpleNamespace(road_pool=classed, _veg_jobs={}, _veg_job_lock=threading.Lock(), out_dir="/o",
                            vfs_dir="/v")
        fut, i = earthd.Server._veg_geo_job(s, SimpleNamespace(id=3, lat=1.0, lon=2.0), 15, 5, 6, False)
        self.assertTrue(fut.cancelled())
        self.assertEqual((i, s._veg_jobs), (0, {}))

    def test_activation_table(self):
        """Bound once at startup: the small tier's compact layout on the local SlotPool route only."""
        w = smallorder.wanted
        self.assertTrue(w("small", True, False, True))
        self.assertFalse(w("small", False, False, True), "BNGE_SMALL_COMPACT=off: the small layout")
        self.assertFalse(w("small", True, True, True), "BNE_V2_HOST: the Rust scheduler's classes")
        self.assertFalse(w("small", True, False, False), "BNGE_ROAD_SLOTS=off: RespawningPool")
        for tier in (None, "default", "high", "lean", "emergency"):
            self.assertFalse(w(tier, True, False, True), tier)
            self.assertFalse(w(tier, False, False, True), tier)

    def test_t8_activation_table_with_road_order(self):
        """T8 (tq528 D6): BNGE_ROAD_ORDER off, unset or anything else: exactly dev's answer (the small tier's compact
        layout on the local SlotPool route: "small"; else None: a plain SlotPool / RespawningPool / the v2 host's).
        roads-first: the small tier's compact layout still "small" (unchanged); the other non-compact layouts on the
        local SlotPool route "roads-first"; BNE_V2_HOST, BNGE_ROAD_SLOTS=off and the lean tiers' compact layout: None."""
        def dev(tier, compact, v2_on, road_slots):         # (dev aaf350584's wanted)
            return tier == "small" and bool(compact) and not v2_on and bool(road_slots)
        for tier in (None, "default", "high", "small", "lean", "emergency"):
            for compact in (False, True):
                for v2_on in (False, True):
                    for slots in (False, True):
                        case = (tier, compact, v2_on, slots)
                        for order in ("", "off", "0", "roads_first", "garbage"):
                            got = smallorder.wanted(*case, order)
                            self.assertEqual(got, "small" if dev(*case) else None, (case, order))
                        self.assertEqual(smallorder.wanted(*case), "small" if dev(*case) else None, case)
                        rf = smallorder.wanted(*case, "roads-first")
                        want = ("small" if dev(*case) else
                                "roads-first" if not compact and not v2_on and slots else None)
                        self.assertEqual(rf, want, case)

    def test_t8_v2_pool_constructs_what_dev_constructs(self):
        """T8: v2_pool off (classed None / False): pools.SlotPool(None, name, n, **kwargs) as dev; "small" (or True):
        ClassedSlotPool; "roads-first": RoadsFirstSlotPool; slots off: RespawningPool whatever the order; BNE_V2_HOST:
        SlotPool(sched) whatever the order."""
        made = []

        def rec(tag):
            return lambda *a, **k: made.append((tag, a, k)) or tag
        with unittest.mock.patch.object(pools, "SlotPool", rec("S")), \
                unittest.mock.patch.object(pools, "RespawningPool", rec("R")), \
                unittest.mock.patch.object(smallorder, "ClassedSlotPool", rec("C")), \
                unittest.mock.patch.object(smallorder, "RoadsFirstSlotPool", rec("F")):
            with unittest.mock.patch.object(earthd.v2host, "ON", False):
                for classed in (None, False):
                    self.assertEqual(earthd.v2_pool("road tile", 4, 1, slots=True, classed=classed, x=1), "S")
                self.assertEqual(made, [("S", (None, "road tile", 4), {"x": 1})] * 2, "the off path: dev's call")
                made.clear()
                self.assertEqual(earthd.v2_pool("road tile", 4, 1, slots=True, classed="small", x=1), "C")
                self.assertEqual(earthd.v2_pool("road tile", 4, 1, slots=True, classed="roads-first", x=1), "F")
                self.assertEqual(made, [("C", (None, "road tile", 4), {"x": 1}), ("F", (None, "road tile", 4),
                                                                                     {"x": 1})])
                self.assertEqual(earthd.v2_pool("road tile", 4, 1, slots=False, classed="roads-first"), "R")
            with unittest.mock.patch.object(earthd.v2host, "ON", True), \
                    unittest.mock.patch.object(earthd.v2host, "sched", lambda: "sched"):
                self.assertEqual(earthd.v2_pool("road tile", 4, 1, slots=True, classed="roads-first"), "S")
                self.assertEqual(made[-1][1][0], "sched")

    def test_t8_road_order_read_once_at_import(self):
        """T8: BNGE_ROAD_ORDER read once at earthd's import (as BNGE_ROAD_SLOTS), handed to wanted() by main_async;
        default off (unset)."""
        import inspect
        whole = inspect.getsource(earthd)
        self.assertEqual(len(re.findall(r"BNGE_ROAD_ORDER", re.sub(r"#.*", "", whole))), 1)
        self.assertRegex(whole, r"\nROAD_ORDER = os\.environ\.get\(\"BNGE_ROAD_ORDER\", \"\"\)\.strip\(\)\.lower\(\)\n")
        if "BNGE_ROAD_ORDER" not in os.environ:
            self.assertEqual(earthd.ROAD_ORDER, "")
        self.assertIn('log.info("road processes: road tiles first', inspect.getsource(earthd.main_async))

    def test_v2_pool_routes(self):
        made = []
        with unittest.mock.patch.object(pools, "SlotPool", lambda *a, **k: made.append(("slot", a[0])) or "S"), \
                unittest.mock.patch.object(pools, "RespawningPool", lambda *a, **k: made.append(("resp",)) or "R"), \
                unittest.mock.patch.object(smallorder, "ClassedSlotPool",
                                           lambda *a, **k: made.append(("classed", a[0])) or "C"), \
                unittest.mock.patch.object(earthd.v2host, "ON", False):
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=True), "S")
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=False), "R")
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=True, classed=True), "C")
            self.assertEqual(earthd.v2_pool("road tile", 2, 1, slots=False, classed=True), "R")
        self.assertEqual(made, [("slot", None), ("resp",), ("classed", None), ("resp",)])

    def test_abandon_old_drops_the_old_place(self):
        left = []
        pool = SimpleNamespace(place_left=lambda aids: left.append(list(aids)) or 0)
        s = SimpleNamespace(connections=[], warm_cv=threading.Condition(), warm_want=[1], road_pool=pool)
        conn = SimpleNamespace(s=s)
        with unittest.mock.patch.object(earthd.Server, "set_abandoned", lambda *a, **k: True):
            earthd.Connection.abandon_old(conn, 4)
        self.assertEqual(left, [[4]])
        # (a plain pool: nothing called)
        s.road_pool = SimpleNamespace()
        with unittest.mock.patch.object(earthd.Server, "set_abandoned", lambda *a, **k: True):
            earthd.Connection.abandon_old(conn, 5)

    def test_abandon_old_forgets_the_left_anchors_tree_batches(self):
        """P3: the left anchor's cancelled trees batch records go (one per abandoned batch key otherwise kept)."""
        gone, live = concurrent.futures.Future(), concurrent.futures.Future()
        gone.cancel()
        jobs = {(4, 15, False, False): (gone, []), (6, 15, False, False): (live, [])}
        pool = SimpleNamespace(place_left=lambda aids: 1)
        s = SimpleNamespace(connections=[], warm_cv=threading.Condition(), warm_want=[], road_pool=pool,
                            _veg_jobs=jobs, _veg_job_lock=threading.Lock())
        with unittest.mock.patch.object(earthd.Server, "set_abandoned", lambda *a, **k: True):
            earthd.Connection.abandon_old(SimpleNamespace(s=s), 4)
        self.assertEqual(list(jobs), [(6, 15, False, False)])

    def test_unabandon_old_puts_the_place_back(self):
        """F2: a teleport rolled back (unabandon_old): the pool takes the old anchors' submits again."""
        back = []
        s = SimpleNamespace(road_pool=SimpleNamespace(place_back=lambda aids: back.append(list(aids))))
        conn = SimpleNamespace(s=s, abandoned_from=[4, 5])
        with unittest.mock.patch.object(earthd.Server, "set_abandoned", lambda *a, **k: True):
            earthd.Connection.unabandon_old(conn)
        self.assertEqual(back, [[4, 5]])
        s.road_pool = SimpleNamespace()         # (a plain pool: nothing called)
        conn.abandoned_from = [6]
        with unittest.mock.patch.object(earthd.Server, "set_abandoned", lambda *a, **k: True):
            earthd.Connection.unabandon_old(conn)

    def test_main_async_binds_activation_once(self):
        """T2 (rv2 P3): main_async binds the classed pool from wanted(tier, the actual compact layout, BNE_V2_HOST,
        BNGE_ROAD_SLOTS) once and hands exactly that flag to the road pool (no other classed= anywhere)."""
        import inspect
        src = inspect.getsource(earthd.main_async)
        self.assertRegex(src, r"small_order = smallordermod\.wanted\(getattr\(args, \"tier\", None\), compact, "
                              r"v2host\.ON, ROAD_SLOTS, ROAD_ORDER\)")
        self.assertRegex(src, r"compact = lean or \(getattr\(args, \"tier\", None\) == \"small\" and SMALL_COMPACT\)")
        self.assertEqual(len(re.findall(r"\bclassed=", src)), 1)
        self.assertRegex(src, r"road_pool = v2_pool\(.*\n\s*\"road tile\", args\.road_processes, v2host\.P1, "
                              r"slots=ROAD_SLOTS, classed=small_order,")
        whole = inspect.getsource(earthd)
        self.assertEqual(len(re.findall(r"\bclassed=small_order\b", whole)), 1)


class TeleportOwnershipTest(unittest.TestCase):
    """G3 (Codex round 2): a teleport's departure belongs to the prepare that made it. A superseded prepare (A->B,
    then A->C before B is ready) that fails reopens only what no later prepare departed again; the newest prepare's
    failure puts everything back (the mod stays where it is). A teleport after an ordinary rebase also drops the
    rebased-away anchor's queued far and trees jobs where no connection is on or pins it (BeamMP guard kept)."""

    def make_pool(self):
        with unittest.mock.patch.object(pools, "RespawningPool", FakeSlot):
            p = smallorder.ClassedSlotPool(None, "test", 1)
        self.addCleanup(p.shutdown, wait=True, cancel_futures=True)
        return p

    def server(self, pool):
        return SimpleNamespace(abandoned=set(), connections=[], warm_cv=threading.Condition(), warm_want=[],
                               write_abandoned=lambda: None, road_pool=pool, anchors={}, anchors_preparing={})

    def conn(self, s, active):
        c = object.__new__(earthd.Connection)
        c.s, c.active, c.closing = s, active, False
        c.anchor_pins, c.preparing_aid = {}, None
        c.wake = threading.Event()
        c.send = lambda m: True
        s.connections.append(c)
        return c

    def run_two_prepares(self, c, fail):
        """A->B (teleport, B's prepare), then A->C (teleport, C's prepare) before B is ready, as _prepare_anchor
        does it (abandon_old of the active anchor, then of the place still being prepared); then the prepare named
        in fail raises. Returns after that failure, the other still pending (cancelled at cleanup)."""
        gates = {"B": None, "C": None}
        ids = {"B": 10, "C": 11}

        async def fake(msg, progress):
            req = msg["requestId"]
            c.teleport_pending = True
            c.abandon_old(c.active, progress.get("seq"))
            prev = c.preparing_aid
            if prev is not None and prev != c.active:
                c.abandon_old(prev, progress.get("seq"))
            c._pin_anchor(ids[req], progress)
            c.preparing_aid = ids[req]
            await gates[req].wait()
            raise RuntimeError(f"{req} failed")

        async def main():
            import asyncio
            gates["B"], gates["C"] = asyncio.Event(), asyncio.Event()
            c._prepare_anchor = fake
            tb = asyncio.create_task(c.prepare_anchor({"requestId": "B"}))
            await asyncio.sleep(0)
            tc = asyncio.create_task(c.prepare_anchor({"requestId": "C"}))
            await asyncio.sleep(0)
            gates[fail].set()
            await (tb if fail == "B" else tc)
            other = tc if fail == "B" else tb
            other.cancel()
            try:
                await other
            except asyncio.CancelledError:
                pass
        import asyncio
        with unittest.mock.patch.object(earthd.log, "exception", lambda *a, **k: None):
            asyncio.run(main())

    def test_superseded_teleport_failure_does_not_reopen_departure(self):
        """rv2/rv1: B fails while C is pending: A stays departed (the pool's late submits for A cancelled, the
        server's abandoned set keeps A), the pause stays on."""
        p = self.make_pool()
        s = self.server(p)
        c = self.conn(s, 1)
        self.run_two_prepares(c, "B")
        self.assertIn(1, s.abandoned, "B's failure reopened A while C is pending")
        self.assertTrue(c.teleport_pending, "B's failure lifted C's pause")
        self.assertTrue(p.submit_far(1, abs, -1).cancelled(), "a delayed far request from A entered the queue")
        self.assertTrue(p.submit_soon_lazy(abs, lambda: ((-2,), {}), tag=1).cancelled())

    def test_superseded_teleport_failure_then_commit_keeps_departure(self):
        """rv3: B fails after C marked A left; the client ignores B's stale error and waits for C; C's commit (the
        departure kept: abandoned_from cleared) leaves A's queue closed."""
        p = self.make_pool()
        s = self.server(p)
        c = self.conn(s, 1)
        self.run_two_prepares(c, "B")
        c.abandoned_from = None             # (commit_anchor: the places left stay left)
        self.assertTrue(p.submit_far(1, abs, -1).cancelled(), "C's commit left A's queue reopened")

    def test_newest_teleport_failure_reopens_everything(self):
        """C (the newest, the one the mod waits for) fails: every departure goes back (the mod stays on A)."""
        p = self.make_pool()
        s = self.server(p)
        c = self.conn(s, 1)
        self.run_two_prepares(c, "C")
        self.assertNotIn(1, s.abandoned)
        self.assertFalse(c.teleport_pending)
        self.assertEqual(p.submit_far(1, abs, -1).result(timeout=30), 1)

    def test_prepare_passes_its_seq_to_abandon_old(self):
        import inspect
        src = inspect.getsource(earthd.Connection._prepare_anchor)
        self.assertIn('self.abandon_old(old.id, progress.get("seq"))', src)
        self.assertIn('self.abandon_old(prev, progress.get("seq"))', src)
        self.assertIn('self.unabandon_old(progress.get("seq"))', inspect.getsource(earthd.Connection.prepare_anchor))

    def test_teleport_after_rebase_drops_the_rebased_away_anchor(self):
        """rv3 P2 (second item): far tiles queued on A, an ordinary rebase A->B, then a teleport from B: A's queued
        far and trees jobs drop too (nobody on A) and A's late submits come back cancelled; another player's anchor
        (3) and its rebased-away anchor (4) keep theirs."""
        p = self.make_pool()
        gate = threading.Event()
        first = p.submit(gate.wait, 30)
        while not first.running():
            threading.Event().wait(0.01)
        self.addCleanup(gate.set)
        s = self.server(p)
        c = self.conn(s, 1)
        other = self.conn(s, 4)
        far_a = [p.submit_far(1, abs, -k) for k in range(4)]
        tree_a = p.submit_soon_lazy(abs, lambda: ((-9,), {}), tag=1)
        earthd.Connection.note_rebase(other, 4, 3)
        other.active = 3
        far_o = [p.submit_far(3, abs, -5), p.submit_far(4, abs, -6)]
        earthd.Connection.note_rebase(c, 1, 2)          # (commit_anchor of an ordinary rebase)
        c.active = 2
        earthd.Connection.abandon_old(c, 2, 1)
        self.assertTrue(all(f.cancelled() for f in far_a) and tree_a.cancelled(), "A's queued jobs survived")
        self.assertTrue(p.submit_far(1, abs, -7).cancelled(), "A's late submit entered")
        self.assertFalse(any(f.cancelled() for f in far_o), "another player's jobs dropped")
        gate.set()
        self.assertEqual([f.result(timeout=30) for f in far_o], [5, 6])

    def test_rebase_then_teleport_keeps_an_anchor_another_player_is_on(self):
        p = self.make_pool()
        s = self.server(p)
        c = self.conn(s, 1)
        self.conn(s, 1)                     # (another player on A)
        earthd.Connection.note_rebase(c, 1, 2)
        c.active = 2
        earthd.Connection.abandon_old(c, 2, 1)
        self.assertEqual(p.submit_far(1, abs, -3).result(timeout=30), 3)
        self.assertTrue(p.submit_far(2, abs, -4).cancelled())

    def test_commit_anchor_notes_the_rebase(self):
        import inspect
        src = inspect.getsource(earthd.Connection.commit_anchor)
        self.assertIsNotNone(re.search(r"Connection\.note_rebase\(self, old\.id if old is not None else None, aid\)",
                                       src), "commit_anchor does not note the rebase")


class ClosureTest(unittest.TestCase):
    """T4: the files this change touches are outside revisit.source_closure (its code key, the kept roads, trees,
    plans and far tiles, unchanged), no closure module imports smallorder, and it reads no environment (no new key)."""
    CHANGED = ("earthd.py", "smallorder.py")

    def test_outside_the_closure(self):
        closure = revisit.source_closure(SERVER)
        self.assertIn("pools.py", closure, "pools.py is keyed: the lanes live outside it")
        self.assertEqual(set(self.CHANGED) & set(closure), set())
        for name in closure:
            with open(os.path.join(SERVER, name), encoding="utf-8") as f:
                self.assertNotRegex(f.read(), r"\bsmallorder\b", name)

    def test_t9_road_order_moves_no_revisit_key(self):
        """T9 (tq528 D6): BNGE_ROAD_ORDER (a BNGE_ name) is no build switch: revisit.code_key and switches_key are the
        same set or unset (the kept roads, trees, plans and far tiles keep their keys). Unset (the default) the terrain
        blocks' env_key is dev's too; set, blockcache.env_key keys it (KEYED in tests/test_env_keys.py: ROUTE would
        need blockcache._ENV_IGNORED, inside the closure)."""
        import blockcache

        def keys(value):
            env = {k: v for k, v in os.environ.items() if k != "BNGE_ROAD_ORDER"}
            if value is not None:
                env["BNGE_ROAD_ORDER"] = value
            with unittest.mock.patch.dict(os.environ, env, clear=True), \
                    unittest.mock.patch.object(revisit, "_code", []), \
                    unittest.mock.patch.object(revisit, "_switches", [], create=True):
                return (revisit.keyed_env("BNGE_ROAD_ORDER"), revisit.code_key(), revisit.switches_key(),
                        blockcache.env_key())
        off, on = keys(None), keys("roads-first")
        self.assertFalse(off[0] or on[0])
        self.assertEqual(off[1:3], on[1:3])
        self.assertNotIn("BNGE_ROAD_ORDER", dict(off[3]))
        self.assertEqual(dict(on[3]).get("BNGE_ROAD_ORDER"), "roads-first")

    def test_no_environment_read(self):
        with open(os.path.join(SERVER, "smallorder.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIsNone(re.search(r"\benviron\b|getenv|import os\b", src))

    def test_changed_earthd_parts_read_no_environment(self):
        """T4 (rv2 P3): every earthd function this change touches reads no environment (no new keyed env knob);
        ROAD_SLOTS and SMALL_COMPACT are existing knobs read at import."""
        import inspect
        parts = [earthd.v2_pool, earthd.Server.build_far_geo, earthd.Server._veg_geo_job, earthd.Server.build_veg_geo,
                 earthd.Server.forget_left_veg_jobs, earthd.Connection.build_far_geo, earthd.Connection.abandon_old,
                 earthd.Connection.unabandon_old, earthd.Connection.note_rebase,
                 earthd.Connection.build_veg_geo.fget, earthd.Connection.build_veg_geo_at_run,
                 earthd.Connection.prepare_anchor]
        for fn in parts:
            self.assertIsNone(re.search(r"\benviron\b|getenv", inspect.getsource(fn)), fn.__qualname__)
        src = inspect.getsource(earthd.main_async)
        i = src.index("small_order = ")
        self.assertIsNone(re.search(r"\benviron\b|getenv", src[i - 300:i + 900]))


if __name__ == "__main__":
    unittest.main()
