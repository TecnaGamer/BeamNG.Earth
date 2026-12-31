"""The lidar off planning's critical path and what was planned on the rule planned again (2026-11-13): a planning
process takes a cell's lidar only when it is on disk (the rule at once otherwise, asked of the server's prefetch), the
server's prefetch reads the cells nearest the player first and never stops, the late work builds short road content
again once its lidar is in, and its complete plans replace the run's short ones where they are read from disk; nothing
made short is ever kept or read as complete."""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import blockworker  # noqa: E402
import grading  # noqa: E402
import lateground  # noqa: E402
import latework  # noqa: E402
import mapcells  # noqa: E402
import plancache  # noqa: E402
import revisit  # noqa: E402
import roadz  # noqa: E402
import xproc  # noqa: E402
from test_grading import FakeMD  # noqa: E402
from test_roads import features, FRAME  # noqa: E402


_DEFAULT, _ON = lateground.ON, mock.patch.object(lateground, "ON", True)     # (the switch is off by default)


def setUpModule():
    _ON.start()


def tearDownModule():
    _ON.stop()


CELL = mapcells.CellKey(14, 1, 2)


def provider(tmp):
    rz = roadz.RoadZ(tmp, object())
    rz.enabled = rz.lidar = True
    return rz


class PrefetchedGapsTest(unittest.TestCase):
    """gap_answers in a server run with the prefetch: the lidar on disk is taken, none is waited for."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {roadz.PREFETCH_ENV: "1", roadz.SESSION_ENV: f"s{time.monotonic_ns()}"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(roadz, "sources_at", lambda la, lo, lidar=None: ["lidar"])
        p.start()
        self.addCleanup(p.stop)

    def test_not_on_disk_the_rule_at_once_and_asked_for(self):
        rz = provider(self.tmp)
        read = []
        rz.lines = lambda src, key: read.append(key) or time.sleep(2)       # (a slow read: never waited for)
        t0, l0 = time.monotonic(), revisit.thread_lidar_faults()
        got = rz.gap_answers([tuple(CELL)])
        self.assertLess(time.monotonic() - t0, 0.5, "waited for the lidar")
        self.assertEqual(list(got.values()), [None], "the rule meanwhile")
        self.assertGreater(revisit.thread_lidar_faults(), l0, "made on the rule: never kept")
        self.assertEqual(read, [], "read in the planning process")
        self.assertFalse([t for t in threading.enumerate() if t.name == "roadz-gaps"], "a read started")
        want = os.listdir(os.path.join(rz._session_dir(), roadz.WANT_DIR))
        self.assertEqual(want, [f"lidar_{CELL.z}_{CELL.x}_{CELL.y}"], "asked of the server's prefetch")

    def test_on_disk_taken(self):
        rz = provider(self.tmp)
        ln = roadz.Lines.build([], corrected=True)
        ln.gaps = [("f1", (1.0, 2.0), (3.0, 4.0))]
        p = rz._path("lidar", CELL)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").close()               # (the cell's file: the read itself is the stub's)
        rz.lines = lambda src, key: ln
        l0 = revisit.thread_lidar_faults()
        got = rz.gap_answers([tuple(CELL)])
        self.assertEqual(got[CELL], [("f1", (1.0, 2.0), (3.0, 4.0))])
        self.assertEqual(revisit.thread_lidar_faults(), l0, "the lidar's answer: kept")

    def test_pre_cache_still_waits(self):
        with roadz.precache_gaps_wait(0.5):
            self.assertFalse(roadz.prefetched(), "a pre-cache's (and the late work's) builds wait for the lidar")
        self.assertTrue(roadz.prefetched())

    def test_without_the_server_waits_as_before(self):
        with mock.patch.dict(os.environ, {roadz.PREFETCH_ENV: ""}):
            self.assertFalse(roadz.prefetched(), "a probe or tool outside a server run")


class PrefetchQueueTest(unittest.TestCase):
    """RoadZ.prefetch: nearest the player first, the cells planning asked for too, a failed read tried again."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {roadz.SESSION_ENV: f"q{time.monotonic_ns()}"})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(roadz, "sources_at", lambda la, lo, lidar=None: ["lidar"])
        p.start()
        self.addCleanup(p.stop)

    def wait_idle(self, rz, n, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = rz._pf()
            with st["cv"]:
                if len(st["done"]) + len(st["failed"]) >= n and not st["busy"]:
                    return
            time.sleep(0.02)
        self.fail("the prefetch did not finish")

    def test_nearest_first_and_wants(self):
        rz = provider(self.tmp)
        order, gate = [], threading.Event()

        def lines(src, key):
            gate.wait(5)
            order.append((key.x, key.y))
            self.assertTrue(roadz._tl.prefetch, "a prefetch read: never stopped by a rule decision")
            return roadz.Lines.build([])
        rz.lines = lines
        keys = [mapcells.CellKey(14, x, 0) for x in (5, 1, 3)]
        with mock.patch.object(roadz, "PREFETCH_CELLS", 1):
            rz.prefetch(keys, where=lambda k: float(k.x))
            rz._want("lidar", mapcells.CellKey(14, 0, 0))     # (a planning process asked: x 0, the nearest)
            time.sleep(roadz.PREFETCH_POLL_S * 1.5)
            gate.set()
            self.wait_idle(rz, 4)
        # (the first pick may come before the want is seen: the rest nearest first)
        self.assertEqual(sorted(order), [(0, 0), (1, 0), (3, 0), (5, 0)])
        self.assertEqual(order[1:], sorted(order[1:]), "nearest first")
        self.assertEqual(rz.prefetch_state(keys[0]), "done")
        self.assertIsNone(rz.prefetch_state(mapcells.CellKey(14, 9, 9)))

    def test_far_cells_dropped_failed_retried(self):
        rz = provider(self.tmp)
        rz.lines = lambda src, key: None        # (a failed read)
        with mock.patch.object(roadz, "PREFETCH_RETRY_S", 0.0):
            rz.prefetch([mapcells.CellKey(14, 1, 0), mapcells.CellKey(14, 2, 0)],
                        where=lambda k: 1e9 if k.x == 2 else 10.0)
            self.wait_idle(rz, 1)
        self.assertEqual(rz.prefetch_state(mapcells.CellKey(14, 1, 0)), "failed", "its builds do without it")
        self.assertIsNone(rz.prefetch_state(mapcells.CellKey(14, 2, 0)), "the player left it: dropped")

    def test_read_not_stopped_for_the_prefetch(self):
        """_read: a cell this run goes without (_dropped) stops a planning read, not the prefetch's."""
        rz = provider(self.tmp)
        rz._dropped.add(str(CELL))
        boxes = [(0.0, 0.0, 10.0, 10.0)]
        with mock.patch.object(roadz.fast, "_ef", mock.Mock(las_decode=lambda body, bb: (np.zeros((0, 3)),
                                                                                         np.zeros(0, np.uint8)))), \
                mock.patch.object(rz, "_node_bytes", lambda name, k: b""), mock.patch.object(roadz, "PART_CLAIMS", False):
            with self.assertRaises(roadz.LidarDropped):
                rz._read("ds", ["0-0-0-0"], boxes, CELL)
            roadz._tl.prefetch = True
            try:
                xyz, _cls = rz._read("ds", ["0-0-0-0"], boxes, CELL)
            finally:
                roadz._tl.prefetch = False
        self.assertEqual(len(xyz), 0)


class PlanUpgradeTest(unittest.TestCase):
    """A cell planned short in this run, then complete by the late pool (its own run): read complete from disk."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.dict(os.environ, {plancache.RUN_ENV: "run1", xproc.RUN_ENV: "run1"})
        p.start()
        self.addCleanup(p.stop)
        self.f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        self.la, self.lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)

    def grader(self, z, rule=False):
        def elev(la, lo):
            if rule:
                revisit.fault(lidar=True)   # (planned on the lidar rule)
            return z + 0.0 * np.asarray(la)
        g = grading.Grader(FRAME, FakeMD(self.f), elev)
        g.shared = plancache.for_grader(self.dir, g, None, None)
        return g

    def keys(self, g):
        return sorted({k for pl, idx in g.store.planners_of(np.asarray(self.la), np.asarray(self.lo))
                       for k in pl._keys(np.asarray(self.la)[idx], np.asarray(self.lo)[idx])})

    def test_short_stays_short_without_a_complete_copy(self):
        g = self.grader(10.0, rule=True)
        g.apply(self.la, self.lo, np.zeros(50))
        b = self.grader(99.0)                           # (another process of the run)
        for k in self.keys(b):
            self.assertIsNotNone(b.shared.load(k))
            self.assertTrue(b.shared.is_short(k), "the run's short plans: never read as complete")
            self.assertFalse(b.shared.known_complete(k))
        with revisit.scope() as s:
            b.apply(self.la, self.lo, np.zeros(50))
        self.assertFalse(s.complete, "built on short plans: not kept")
        self.assertFalse(any(revisit.has(self.dir, "plans", b.shared._revisit_key(k)) for k in self.keys(b)),
                         "short plans kept")

    def test_late_plans_read_complete(self):
        short = self.grader(10.0, rule=True)
        z_short = short.apply(self.la, self.lo, np.zeros(50))
        with mock.patch.dict(os.environ):
            blockworker.late_env()                      # (the late pool's process)
            self.assertEqual(os.environ[plancache.RUN_ENV], "run1" + blockworker.LATE_RUN)
            self.assertEqual(os.environ[xproc.RUN_ENV], "run1" + blockworker.LATE_RUN)
            late = self.grader(12.0)                    # (its lidar in: other heights, complete)
            z_late = late.apply(self.la, self.lo, np.zeros(50))
            keys = self.keys(late)
            self.assertTrue(all(revisit.has(self.dir, "plans", late.shared._revisit_key(k)) for k in keys), "kept")
        self.assertFalse(np.array_equal(z_short, z_late))
        c = self.grader(99.0)                           # (another process of the first run, reading from disk)
        for k in keys:
            self.assertTrue(os.path.exists(c.shared._path(k) + ".short"), "the run's own file stays short")
        with revisit.scope() as s:
            z_c = c.apply(self.la, self.lo, np.zeros(50))
        np.testing.assert_array_equal(z_c, z_short, "read complete before the server published the cells")
        self.assertFalse(s.complete)
        path = blockworker.late_file(self.dir)
        self.assertEqual(path, c.shared.late_path)
        plancache.late_append(path, keys)
        self.assertIsNotNone(c.shared.load(keys[0]))
        self.assertTrue(c.shared.is_short(keys[0]), "one job, one state: not before the next look")
        self.assertTrue(plancache.published_look(path))
        self.assertFalse(plancache.published_look(path))
        b = self.grader(99.0)
        with revisit.scope() as s:
            z_b = b.apply(self.la, self.lo, np.zeros(50))
        np.testing.assert_array_equal(z_b, z_late, "the complete copy read")
        self.assertTrue(s.complete, "built on complete plans: kept")
        for k in keys:
            self.assertIsNotNone(b.shared.load(k))      # (as is_short's callers: in the thread that read them)
            self.assertFalse(b.shared.is_short(k))
            self.assertTrue(b.shared.known_complete(k))

    def test_off_late_plans_kept_not_compared_and_read_from_disk(self):
        """lateground.ON's default: the kept copy is read by the next process that takes the cell from the disk."""
        import types
        short = self.grader(10.0, rule=True)
        z_short = short.apply(self.la, self.lo, np.zeros(50))
        keys = self.keys(short)
        with mock.patch.object(lateground, "ON", _DEFAULT):
            with mock.patch.dict(os.environ):
                blockworker.late_env()
                late = self.grader(12.0)
                s = types.SimpleNamespace(cache_dir=self.dir, anchor=lambda *a: (late, None), late_reset=lambda: None)
                with mock.patch.object(blockworker, "_s", s):
                    self.assertEqual([blockworker.late_plan(*k) for k in keys * 2], [True] * 2 * len(keys))
                z_late = late.apply(self.la, self.lo, np.zeros(50))
            np.testing.assert_array_equal(self.grader(99.0).apply(self.la, self.lo, np.zeros(50)), z_late)
            np.testing.assert_array_equal(short.apply(self.la, self.lo, np.zeros(50)), z_short, "its memory stays")
        self.assertFalse(os.path.exists(blockworker.late_file(self.dir)))

    def test_a_late_process_reads_complete_unpublished(self):
        self.grader(10.0, rule=True).apply(self.la, self.lo, np.zeros(50))
        with mock.patch.dict(os.environ):
            blockworker.late_env()
            late = self.grader(12.0)
            late.apply(self.la, self.lo, np.zeros(50))
        b = self.grader(99.0)
        b.shared.fresh = True
        for k in self.keys(late):
            self.assertIsNotNone(b.shared.load(k))
            self.assertFalse(b.shared.is_short(k))

    def test_another_threads_short_read_stays_short(self):
        short = self.grader(10.0, rule=True)
        short.apply(self.la, self.lo, np.zeros(50))
        b = self.grader(99.0)
        k = self.keys(b)[0]
        self.assertIsNotNone(b.shared.load(k))          # (this thread: the short file, before the copy came)
        with mock.patch.dict(os.environ):
            blockworker.late_env()
            self.grader(12.0).apply(self.la, self.lo, np.zeros(50))
        plancache.late_append(b.shared.late_path, [k])
        self.assertTrue(plancache.published_look(b.shared.late_path))
        t = threading.Thread(target=b.shared.load, args=(k,))     # (another thread reads the complete copy)
        t.start()
        t.join()
        self.assertTrue(b.shared.is_short(k), "this thread read the short plans: still short")


class LateFileTest(unittest.TestCase):
    def test_half_a_line_is_not_read(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "run", plancache.LATE_CELLS)
        self.assertEqual(plancache.published(p), frozenset())
        self.assertFalse(plancache.published_look(p), "nothing late")
        plancache.late_append(p, {(14, 1, 2), (14, 1, 3)})
        self.assertEqual(plancache.published(p), frozenset(), "a job's state stays its own")
        self.assertTrue(plancache.published_look(p))
        self.assertEqual(plancache.published(p), {"14_1_2", "14_1_3"})
        with open(p, "ab") as f:
            f.write(b"14_7_7 14_7")                 # (an append under way)
        self.assertFalse(plancache.published_look(p))
        self.assertNotIn("14_7_7", plancache.published(p))
        with open(p, "ab") as f:
            f.write(b"_8\n")
        self.assertTrue(plancache.published_look(p))
        self.assertEqual(plancache.published(p), {"14_1_2", "14_1_3", "14_7_7", "14_7_8"})


class LateWorkTest(unittest.TestCase):
    """latework.LateWork: built again once the lidar is in, nearest first (a cell's plans before a geotile), kept or
    tried again, never forever; the run's short plan cells found by its scan."""

    def run_until(self, lw, cond, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end and not cond():
            time.sleep(0.02)
        lw.stop = True
        with lw.cv:
            lw.cv.notify_all()

    def test_waits_for_the_lidar_then_keeps(self):
        state = {"in": False}
        built = []

        class Prov:
            def lidar_wanted(self, c):
                return True

            def lidar_on_disk(self, c):
                return state["in"]

            def prefetch_state(self, c):
                return "busy"

            def prefetch(self, keys):
                pass
        lw = latework.LateWork(lambda k: built.append(k) or True, lambda k: k in built, lambda k: [CELL], Prov())
        with mock.patch.object(latework, "LATE_WAIT_S", 0.05), mock.patch.object(latework, "LATE_POLL_S", 0.05):
            lw.note(1, 1)
            time.sleep(0.3)
            self.assertEqual(built, [], "built before its lidar was in")
            state["in"] = True
            self.run_until(lw, lambda: built)
        self.assertEqual(built, [("g", 1, 1)])
        self.assertEqual(lw.stats["kept"], 1)

    def test_nearest_first_short_retried_then_left(self):
        built = []
        lw = latework.LateWork(lambda k: built.append(k) or False, lambda k: False, lambda k: [], None)
        lw.where = lambda k: float(k[1]) if k[0] == "g" else float(k[2])
        with mock.patch.object(latework, "LATE_RETRY_S", 0.3), mock.patch.object(latework, "LATE_POLL_S", 0.05), \
                mock.patch.object(latework, "LATE_FAR_M", 50.0), mock.patch.object(latework, "CELL_FIRST_M", 15.0):
            with lw.cv:                 # (all queued before the first pick)
                for gx in (30, 10, 20, 99):
                    lw.note(gx, 0)
                lw.note_item(("c", 14, 22, 0))      # (22 m, less CELL_FIRST_M: 7 m, before the 10 m geotile)
            self.run_until(lw, lambda: lw.stats["given_up"] == 4, 10.0)
        self.assertEqual(built[:4], [("c", 14, 22, 0), ("g", 10, 0), ("g", 20, 0), ("g", 30, 0)], "nearest first")
        self.assertNotIn(("g", 99, 0), built, "the far one dropped")
        self.assertEqual(len(built), 4 * latework.LATE_TRIES, "tried LATE_TRIES times, then left to the next visit")
        self.assertEqual(lw.stats["dropped"], 1)

    def test_tries_go_on_when_noted_again(self):
        """Each live build of a short geotile notes it again: LATE_TRIES builds a session, not a note; from 0 only
        once it was kept."""
        built, state = [], {"ok": False}
        lw = latework.LateWork(lambda k: built.append(k) or state["ok"], lambda k: False, lambda k: [], None)
        k = ("g", 5, 5)
        with mock.patch.object(lw, "start"):            # (no thread: the builds are made here)
            for n in range(1, latework.LATE_TRIES + 1):
                lw.note(5, 5)
                self.assertEqual(lw.q[k][0], n - 1)
                lw._one(k, lw.q[k][0])
                if n < latework.LATE_TRIES:
                    lw.where = lambda k: latework.LATE_FAR_M + 1e4      # (the player left: dropped, then back)
                    self.assertIsNone(lw._pick())
                    self.assertNotIn(k, lw.q)
                    lw.where = None
            lw.note(5, 5)
            self.assertNotIn(k, lw.q, "given up: not queued again")
            self.assertEqual((len(built), lw.stats["given_up"]), (latework.LATE_TRIES, 1))
            lw.note(6, 6)
            lw._one(("g", 6, 6), 0)
            state["ok"] = True
            lw._one(("g", 6, 6), 1)
            self.assertNotIn(("g", 6, 6), lw.tried, "kept: forgotten")
            lw.note(6, 6)
            self.assertEqual(lw.q[("g", 6, 6)][0], 0)

    def test_tries_remembered_are_bounded(self):
        lw = latework.LateWork(lambda k: False, lambda k: False, lambda k: [], None)
        with mock.patch.object(lw, "start"), mock.patch.object(latework, "LATE_MAX", 2):
            for gx in (1, 2, 1, 3):
                lw._one(("g", gx, 0), lw.tried.get(("g", gx, 0), 0))
        self.assertEqual(lw.tried, {("g", 1, 0): 2, ("g", 3, 0): 1}, "the one built longest ago goes")

    def test_kept_already_not_built(self):
        built = []
        lw = latework.LateWork(lambda k: built.append(k) or True, lambda k: True, lambda k: [], None)
        with mock.patch.object(latework, "LATE_POLL_S", 0.05):
            lw.note(3, 3)
            self.run_until(lw, lambda: lw.stats["already"])
        self.assertEqual(built, [])

    def test_scan_notes_short_cells_once(self):
        built, scans = [], []

        def scan():
            scans.append(1)
            return [("c", 14, 1, 2)]
        lw = latework.LateWork(lambda k: built.append(k) or True, lambda k: False, lambda k: [], None, scan=scan)
        with mock.patch.object(latework, "LATE_POLL_S", 0.02), mock.patch.object(latework, "LATE_SCAN_S", 0.05):
            lw.start()
            self.run_until(lw, lambda: len(scans) >= 4)
        self.assertEqual(built, [("c", 14, 1, 2)], "planned again once, kept")


    def test_a_dropped_cell_is_noted_again_when_a_player_is_back(self):
        a, b, built = ("c", 14, 1, 2), ("c", 14, 9, 9), []
        lw = latework.LateWork(lambda k: built.append(k) or True, lambda k: False, lambda k: [], None,
                               scan=lambda: [a])
        with mock.patch.object(latework, "LATE_SCAN_S", 0.0), mock.patch.object(lw, "start"):
            lw._scan()
            lw.where = lambda k: latework.LATE_FAR_M + 1e4      # (the player left)
            self.assertIsNone(lw._pick())
            lw._scan()
            self.assertEqual((lw.q, lw.stats["dropped"]), ({}, 1), "not queued while far")
            lw.where = None
            lw._scan()
            self.assertEqual(list(lw.q), [a])
            with mock.patch.object(latework, "LATE_MAX", 1):    # (the queue full: pushed out by another one)
                lw.note_item(b)
                self.assertEqual(list(lw.q), [b])
                del lw.q[b]
                lw._scan()
            self.assertEqual(list(lw.q), [a])
            lw.busy.add(a)
            lw.where = lambda k: latework.LATE_FAR_M + 1e4
            self.assertIsNone(lw._pick(), "dropped while it is built")
            lw._one(a, 0)
            lw.where = None
            lw._scan()
            self.assertEqual((built, lw.q), ([a], {}), "kept: not planned again")


class LateLidarTest(unittest.TestCase):
    """Lidar that fails first: it uses up no tries, and what was planned without it is made again."""

    def lw(self, state, built, build):
        class Prov:
            lidar_wanted = staticmethod(lambda c: True)
            lidar_on_disk = staticmethod(lambda c: state["st"] == "done")
            prefetch_state = staticmethod(lambda c: state["st"])
            prefetch = staticmethod(lambda keys: None)
        lw = latework.LateWork(lambda k: built.append(k) or build(), lambda k: False, lambda k: [CELL], Prov())
        self.addCleanup(setattr, lw, "stop", True)
        for n in ("LATE_RETRY_S", "LATE_WAIT_S", "LATE_DOWN_S", "LATE_POLL_S"):
            p = mock.patch.object(latework, n, 0.02)
            p.start()
            self.addCleanup(p.stop)
        return lw

    def until(self, cond, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end and not cond():
            time.sleep(0.01)
        self.assertTrue(cond())

    def test_down_for_good_one_build_then_in_kept(self):
        state, built = {"st": "failed"}, []
        lw = self.lw(state, built, lambda: state["st"] == "done")
        lw.note_item(("c", *CELL))
        self.until(lambda: built)
        for st in ("busy", "failed", "busy", "failed"):     # (the prefetch reads it again and fails again)
            state["st"] = st
            time.sleep(0.1)
        self.assertEqual(len(built), 1, "built again with nothing new")
        self.assertEqual(lw.stats["given_up"], 0, "a failed cell used up the tries")
        state["st"] = "done"
        lw.lidar_in(CELL)
        self.until(lambda: lw.stats["kept"] == 1)
        self.assertEqual(len(built), 2)

    def test_given_up_starts_over_once_its_cell_is_in(self):
        state, built = {"st": "done"}, []
        lw = self.lw(state, built, lambda: state.get("ok", False))
        lw.note_item(("c", *CELL))
        self.until(lambda: lw.stats["given_up"] == 1)
        state["ok"] = True
        lw.lidar_in(mapcells.CellKey(14, 9, 9))
        self.assertFalse(lw.q, "another cell's lidar")
        lw.lidar_in(CELL)
        self.until(lambda: lw.stats["kept"] == 1)
        self.assertEqual(len(built), latework.LATE_TRIES + 1)

    def test_prefetch_tells_and_the_rule_goes_in_two_processes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {roadz.PREFETCH_ENV: "1", roadz.SESSION_ENV: f"f{time.monotonic_ns()}"}
        with mock.patch.dict(os.environ, env), mock.patch.object(roadz, "sources_at", lambda la, lo, l=None: ["lidar"]), \
                mock.patch.object(roadz.lidarz, "enabled", lambda: False), mock.patch.object(roadz, "PREFETCH_RETRY_S", 0.0):
            a, b, server = provider(tmp), provider(tmp), provider(tmp)      # (two processes and the prefetch's)
            ln = roadz.Lines.build([], corrected=True)
            ln.gaps = [("f1", (1.0, 2.0), (3.0, 4.0))]
            reads, told = [], []

            def lines(src, key, cdn_only=False):
                reads.append(key)
                if len(reads) < 3:
                    return None
                p = server._path("lidar", key)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").close()
                return ln
            for rz in (a, b):
                rz.lines = lambda src, key, cdn_only=False: ln
                self.assertEqual(list(rz.gap_answers([tuple(CELL)]).values()), [None])
                rz.forget_rules()
                self.assertEqual(list(rz.gap_answers([tuple(CELL)]).values()), [None], "no data yet: the rule stays")
            server.lines, server.lidar_in = lines, told.append
            server.prefetch([CELL])
            self.until(lambda: told)
            self.assertEqual((told, len(reads)), ([CELL], 3), "told once, after two failures")
            for rz in (a, b):
                rz.forget_rules()
                l0 = revisit.thread_lidar_faults()
                self.assertEqual(rz.gap_answers([tuple(CELL)])[CELL], ln.gaps)
                self.assertEqual(revisit.thread_lidar_faults(), l0)


class LiveRefreshTest(PlanUpgradeTest):
    """The SAME process, its planner having read the short plans, after blockworker.late_refresh."""

    def test_same_state_gives_the_complete_heights(self):
        import threading as th
        import types
        s = blockworker._State.__new__(blockworker._State)
        s.lock, s.cache_dir, s.md = th.Lock(), self.dir, FakeMD(self.f)
        short = self.grader(10.0, rule=True)
        z_short = short.apply(self.la, self.lo, np.zeros(50))
        s.plan_store, s.graders, s.chunks = short.store, {1: short}, {1: blockworker.heightmap.ChunkCache()}
        with mock.patch.dict(os.environ):
            blockworker.late_env()
            z_all = self.grader(12.0).apply(self.la, self.lo, np.zeros(50))
        np.testing.assert_array_equal(short.apply(self.la, self.lo, np.zeros(50)), z_short, "(memory: still short)")
        path = blockworker.late_file(self.dir)
        with mock.patch.object(blockworker, "_s", s), \
                mock.patch.object(s, "late_refresh", wraps=s.late_refresh) as did:
            blockworker.late_refresh()
            self.assertEqual(did.call_count, 0, "nothing was late")
            plancache.late_append(path, self.keys(short))
            blockworker.late_refresh()
            blockworker.late_refresh()
            self.assertEqual(did.call_count, 1)
        self.assertNotIn("plan_store", s.__dict__)
        self.assertEqual((s.graders, s.chunks), ({}, {}))
        np.testing.assert_array_equal(self.grader(99.0).apply(self.la, self.lo, np.zeros(50)), z_all)


class ChangedBoxesTest(PlanUpgradeTest):
    """late_plan's boxes: where the complete plans stand otherwise than the run's short ones."""

    def boxes(self, z_late):
        """(late_plan's answer, the cell)s of the late pool's process, its elevation z_late, after a short session."""
        import types
        short = self.grader(10.0, rule=True)
        short.apply(self.la, self.lo, np.zeros(50))
        with mock.patch.dict(os.environ):
            blockworker.late_env()
            late = self.grader(z_late)
            s = types.SimpleNamespace(cache_dir=self.dir, anchor=lambda *a: (late, None), late_reset=lambda: None)
            with mock.patch.object(blockworker, "_s", s):
                first = [blockworker.late_plan(*k) for k in self.keys(short)]
                again = [blockworker.late_plan(*k) for k in self.keys(short)]
        self.assertEqual(first, again, "kept before: the same answer")
        self.assertFalse(plancache.published(short.shared.late_path))
        return list(zip(first, self.keys(short))), short

    def test_the_same_plans_give_none(self):
        got, _ = self.boxes(10.0)
        self.assertTrue(got)
        self.assertEqual([b for b, _k in got], [[]] * len(got))

    def test_moved_roads_give_the_ground_they_are_on(self):
        got, _ = self.boxes(12.0)
        got = [b for bs, _k in got for b in bs]
        inside = lambda la, lo: any(s <= la <= n and w <= lo <= e for s, w, n, e in got)     # noqa: E731
        for x, y in ((-190.0, 20.0), (190.0, 20.0), (0.0, -25.0), (0.0, 55.0)):
            la, lo, _ = FRAME.enu_to_geodetic(x, y, 0.0)
            self.assertTrue(inside(float(la), float(lo)), (x, y))
        la, lo, _ = FRAME.enu_to_geodetic(280.0, 280.0, 0.0)
        self.assertFalse(inside(float(la), float(lo)), "no road there")

    def test_an_unreadable_file_gives_the_cell(self):
        import lateground
        with mock.patch.object(plancache, "read_file", side_effect=ValueError):
            for b, k in self.boxes(10.0)[0]:
                self.assertEqual(b, [lateground.cell_degrees(k)])

    def test_a_deck_only_move_gives_its_box(self):
        import lateground
        la, lo, _ = FRAME.enu_to_geodetic(0.0, 0.0, 0.0)
        cell = tuple(mapcells.cell_of(float(la), float(lo)))
        line = np.array([[-300.0, 50.0], [300.0, 50.0]])

        def plans(z, nan=np.nan):
            rows = np.array([[0.0, z, nan], [600.0, z, 1.0]])
            return [], [], [], [], [("k", line, 5.0, rows)], None
        self.assertEqual(lateground.changed_boxes(plans(3.0), plans(3.05), FRAME, cell), [])
        got = lateground.frame_boxes(FRAME, lateground.changed_boxes(plans(3.0), plans(3.2), FRAME, cell))
        self.assertGreater(len(got), 0)
        self.assertLess(got[:, 0].min(), -299.0)
        self.assertGreater(got[:, 2].max(), 299.0)
        self.assertLess(got[:, 3].max(), 50.0 + 200.0)
        self.assertTrue(lateground.changed_boxes(plans(3.0), plans(3.0, nan=0.0), FRAME, cell), "a number from none")
        self.assertTrue(lateground.changed_boxes(plans(3.0), ([], [], [], [], None, None), FRAME, cell), "a deck gone")


class LateIdleTest(unittest.TestCase):
    def test_waits_for_room(self):
        built, room = [], {"ok": False}
        lw = latework.LateWork(lambda k: built.append(k) or True, lambda k: False, lambda k: [], None,
                               idle=lambda: room["ok"])
        with mock.patch.object(latework, "LATE_POLL_S", 0.02):
            lw.note(1, 1)
            time.sleep(0.2)
            self.assertEqual(built, [], "built while the live work had no room")
            room["ok"] = True
            LateWorkTest.run_until(self, lw, lambda: built)
        self.assertEqual(built, [("g", 1, 1)])


class ServerGlueTest(unittest.TestCase):
    """earthd.Server's late glue: the run's short plan cells found, an item's cells round it."""

    def test_scan_and_cells(self):
        import types
        import earthd
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {plancache.RUN_ENV: "r1"}):
            # (where the run's PlanCache keeps them: r10/iso1/<sig>, tq557 iso-F; r10/<sig> of before not scanned)
            sig = plancache.PlanCache(os.path.join(d, "plans", "r1"), "w1s1").dir
            self.assertEqual(sig, os.path.join(d, "plans", "r1", plancache.FRAMES, "iso1", "w1s1"))
            os.makedirs(sig)
            old = os.path.join(d, "plans", "r1", plancache.FRAMES, "w1s1")
            os.makedirs(old)
            open(os.path.join(old, "14_5_6.npz.short"), "wb").close()
            for name in ("14_1_2.npz", "14_1_2.npz.short", "14_3_4.npz", "14_3_4.npz.complete"):
                open(os.path.join(sig, name), "wb").close()
            self.assertEqual(earthd.Server.late_scan(types.SimpleNamespace(cache_dir=d)), [("c", 14, 1, 2)])
        self.assertIn(CELL, earthd.Server.late_cells(("c", *CELL)))
        la, lo = CELL.center()
        import geotiles
        gx, gy = geotiles.tile_of(la, lo)[:2]
        self.assertIn(CELL, earthd.Server.late_cells(("g", gx, gy)))


if __name__ == "__main__":
    unittest.main()
