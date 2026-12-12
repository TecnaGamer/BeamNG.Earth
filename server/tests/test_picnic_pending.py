"""tq532 (policy ii, the user's ruling on tq520 U4): a road tile whose OSM picnic cells were asked for without waiting
(picnicsource.Source.cells(wait=False)) and were still being read at that read is not kept (revisit.fault: the
"publish only clean" rule of every short input), and the job trace counts it ("picnic_pending"). A read that ended
(features, failed, the file down) is not pending: such a tile is kept as before, the same bytes. The skin of a
geotile whose content was short only of picnic tables is not made short by it (it reads no props)."""
import ast
import importlib.util
import pickle
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(Path(__file__).resolve().parent)]

import jobtrace  # noqa: E402
import mapcells  # noqa: E402
import picnic  # noqa: E402
import picnicsource  # noqa: E402
import revisit  # noqa: E402

_spec = importlib.util.spec_from_file_location("test_jobtrace_cpu_glue_tq532", str(Path(__file__).with_name(
    "test_jobtrace_cpu.py")))
_cpu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_cpu)
FakeEf, _guarded = _cpu.FakeEf, _cpu._guarded


def traced(ef):
    """The trace on with a fake writer (test_jobtrace_cpu.Traced's patches)."""
    import contextlib
    st = contextlib.ExitStack()
    for p in (mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", ef),
              mock.patch.dict(jobtrace._windows, clear=True), mock.patch.dict(jobtrace._waiting, clear=True),
              mock.patch.dict(jobtrace._wseq, clear=True), mock.patch.object(jobtrace, "_tick_loop", lambda: None),
              mock.patch.dict(jobtrace._tick, pid=None, thread=None, census=None)):
        st.enter_context(p)
    return st


class Key:
    def __init__(self, z=14, x=1, y=2):
        self.z, self.x, self.y = z, x, y

    def __str__(self):
        return f"{self.z}/{self.x}/{self.y}"


def source(read):
    """A picnicsource.Source with only what cells / prefetch / _later use; read(key, kind) is its cell read."""
    src = picnicsource.Source.__new__(picnicsource.Source)
    src._lock, src._down, src._ready, src._threads = threading.Lock(), False, {}, {}
    src._cell = read
    return src


class SourceTest(unittest.TestCase):
    def test_a_cell_still_being_read_is_pending(self):
        gate = threading.Event()
        src = source(lambda key, kind: gate.wait(5) and ["feats"])
        k = Key()
        src.prefetch([k])
        pend = []
        self.assertEqual(src.cells([k], wait=False, pending=pend), [])
        self.assertEqual(pend, [k], "requested at the build's start, not read yet: pending")
        gate.set()
        src._threads[(14, 1, 2)].join(5)
        pend = []
        self.assertEqual(src.cells([k], wait=False, pending=pend), [["feats"]])
        self.assertEqual(pend, [], "read: not pending")

    def test_a_cell_first_asked_at_the_read_is_pending(self):
        gate = threading.Event()
        src = source(lambda key, kind: gate.wait(5) and ["feats"])
        pend = []
        self.assertEqual(src.cells([Key(14, 3, 4)], wait=False, pending=pend), [])
        self.assertEqual(len(pend), 1)
        gate.set()
        src._threads[(14, 3, 4)].join(5)

    def test_a_failed_read_is_not_pending(self):
        src = source(lambda key, kind: None)
        k = Key()
        src.prefetch([k])
        src._threads[(14, 1, 2)].join(5)
        pend = []
        self.assertEqual(src.cells([k], wait=False, pending=pend), [])
        self.assertEqual(pend, [], "the read ended without features: kept without them, as before")

    def test_a_read_that_raised_is_not_pending(self):
        def boom(key, kind):
            raise OSError("range read failed")
        src = source(boom)
        k = Key()
        with mock.patch.object(threading, "excepthook", lambda args: None):
            src.prefetch([k])
            src._threads[(14, 1, 2)].join(5)
        pend = []
        self.assertEqual(src.cells([k], wait=False, pending=pend), [])
        self.assertEqual(pend, [])

    def test_the_file_down_is_not_pending(self):
        src = source(lambda key, kind: self.fail("no read when down"))
        src._down = True
        pend = []
        self.assertEqual(src.cells([Key()], wait=False, pending=pend), [])
        self.assertEqual(pend, [])

    def test_a_failure_elsewhere_keeps_a_running_read_pending(self):
        """Codex r1 P2-1: cell B's failure sets the source down while cell A's read still runs: A stays pending."""
        gate, started = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        a, b = Key(14, 1, 2), Key(14, 1, 3)

        def read(key, kind):
            if key is a:
                started.set()
                gate.wait(5)
                return ["feats"]
            src._down = True            # (as _cell does when the file fails)
            return None
        src = source(read)
        src.prefetch([a])
        self.assertTrue(started.wait(2))
        src.prefetch([b])
        src._threads[(14, 1, 3)].join(5)
        self.assertTrue(src._down)
        pend = []
        self.assertEqual(src.cells([a, b], wait=False, pending=pend), [])
        self.assertEqual(pend, [a], "A's read still runs: pending; B failed: not")
        gate.set()
        src._threads[(14, 1, 2)].join(5)
        pend = []
        self.assertEqual(src.cells([a], wait=False, pending=pend), [["feats"]])
        self.assertEqual(pend, [])

    def test_a_read_ending_between_the_checks_is_never_lost(self):
        """The read ends after cells saw no features but before it looked at the thread: its features are used (the
        thread sets them before it ends), never 'not pending and none'."""
        src = source(lambda key, kind: ["feats"])
        k = Key()

        class Done:
            def is_alive(self):
                src._ready[(14, 1, 2)] = ["feats"]       # (finished just now)
                return False
        src._later = lambda key: Done()
        pend = []
        self.assertEqual(src.cells([k], wait=False, pending=pend), [["feats"]])
        self.assertEqual(pend, [])


class FaultTest(unittest.TestCase):
    def test_pending_faults_the_build_once_and_ready_does_not(self):
        with revisit.scope() as b:
            self.assertEqual(picnic.pending_fault([]), 0)
        self.assertTrue(revisit.saveable(b), "nothing pending: kept")
        with revisit.scope() as b:
            self.assertEqual(picnic.pending_fault([Key(), Key(14, 1, 3)]), 1)
        self.assertFalse(revisit.saveable(b), "a pending picnic cell at the read: not kept")
        self.assertEqual((b.n, b.lidar), (1, 0))

    def test_pending_is_the_readers_fault_not_the_process(self):
        o0 = revisit._orphans[0]
        picnic.pending_fault([Key()])           # (no scope in this thread)
        self.assertEqual(revisit._orphans[0], o0, "here=True: no other build is made short by it")

    def test_osm_fn(self):
        self.assertIsNone(picnic.osm_fn(None, []))
        gate = threading.Event()
        src = source(lambda key, kind: gate.wait(5) and ["feats"])
        pend = []
        fn = picnic.osm_fn(src, pend)
        self.assertEqual(fn([Key()]), [])
        self.assertEqual(len(pend), 1)
        gate.set()
        src._threads[(14, 1, 2)].join(5)

    def test_counter_with_the_trace_on(self):
        ef = FakeEf()
        with mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", ef):
            with revisit.scope():
                picnic.pending_fault([mapcells.CellKey(14, 5, 6), mapcells.CellKey(14, 5, 7)])
                picnic.pending_fault([])
        recs = [r for r in ef.lines if r["ev"] == "picnic_pending"]
        self.assertEqual(len(recs), 1, ef.lines)
        self.assertEqual(recs[0]["n"], 2)
        self.assertEqual(recs[0]["cells"], ["14_5_6", "14_5_7"])
        self.assertIn("job", recs[0])

    def test_counter_off_costs_nothing(self):
        def boom(*a, **k):
            raise AssertionError("called with the trace off")
        self.assertFalse(jobtrace.ON)
        with mock.patch.object(jobtrace, "picnic_pending", boom), revisit.scope() as b:
            self.assertEqual(picnic.pending_fault([Key()]), 1)
        self.assertEqual(b.n, 1)
        for f in ("picnic.py", "blockworker.py", "earthd.py", "picnicsource.py"):
            stack = []

            def visit(n):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "picnic_pending"
                        and isinstance(n.func.value, ast.Name) and n.func.value.id == "jobtrace"):
                    self.assertTrue(_guarded(n, stack), f"{f}:{n.lineno}: not behind jobtrace.ON")
                stack.append(n)
                for c in ast.iter_child_nodes(n):
                    visit(c)
                stack.pop()
            visit(ast.parse((HERE / f).read_text(encoding="utf-8")))


def _table_rows(frame, infra_fn, land_fn, box, elev, osm_fn=None, bld_fn=None):
    """picnic.rows with the real read (osm_fn) and one table per feature found at the tile's centre: the content's bytes
    depend on whether the picnic cell was read (the harness's map has no parks)."""
    if osm_fn is None:
        return []
    found = osm_fn([mapcells.CellKey(14, 1, 2)])
    cx, cy = (float(box[0]) + float(box[2])) / 2, (float(box[1]) + float(box[3])) / 2
    return [[picnic.G_TABLE, round(cx, 2), round(cy, 2), 0.0, 0.0, 1.0, picnic.TABLE_H, 0.0] for _ in found]


class ConvergenceTest(unittest.TestCase):
    """Coordinator (tq532): the output a run ends with does not depend on thread timing. Order A: the tile read while the
    picnic cell's read still runs (not kept), then built again once it settled (kept). Order B: only the settled read.
    The final content, the kept copy and the skin are the same bytes in both orders, either order first."""

    def setUp(self):
        GeotileTest.setUp(self)
        p = mock.patch.object(picnic, "rows", _table_rows)
        p.start()
        self.addCleanup(p.stop)

    def build(self, *a):
        return GeotileTest.build(self, *a)

    def kept(self, cache):
        return GeotileTest.kept(self, cache)

    def files(self, folder):
        return {p.name: p.read_bytes() for p in sorted((self.root / folder).iterdir()) if p.is_file()}

    def kept_files(self, cache, folder):
        bw = self.bw
        bw._s.cache_dir = str(self.root / cache)
        (self.root / folder).mkdir()
        with mock.patch.object(bw, '_tile_parts', side_effect=AssertionError('not kept')):
            bw._geo_content(self.gx, self.gy, 15, str(self.root / folder), '/test', True, False, False, False, 0., None,
                            'FR', self.profile)
        return self.files(folder)

    def skin(self, folder, cache):
        """The skin of anchor 1 over the content in folder (a skin-only job: its content never built here), kept in
        cache: (its files, its revisit key)."""
        import os
        bw = self.bw
        bw._s.cache_dir = str(self.root / cache)
        before = set(self.files(folder))
        ckey = bw._geo_content_key(self.tile.key, 15, True, False, False, False, 0., None, 'FR',
                                   pole_profile=self.profile, models_dir=os.path.dirname(str(self.root / folder)))
        lat, lon = self.tile.frame.lat0, self.tile.frame.lon0
        res = bw._geo_skin(1, lat, lon, 15, self.gx, self.gy, str(self.root / folder), '/test', True, 0., 1 / 32,
                           lambda: self.fail('a skin-only job: the content is there'), ckey)
        self.assertIsNotNone(res)
        self.assertIsNot(res[1].get("complete"), False, "the skin is whole")
        k = bw._skin_key(ckey, lat, lon, 15, True, 0., 1 / 32)
        self.assertIsNotNone(revisit.load(str(self.root / cache), "rskin", k), "the skin kept")
        return {n: b for n, b in self.files(folder).items() if n not in before}, k

    def order_a(self, tag):
        """Read while running (not kept, no table), then settled: built again and kept."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        src = source(lambda key, kind: gate.wait(10) and ["feat"])
        res, short = self.build(f"a1{tag}", f"ca{tag}", src)
        self.assertIs(res[2].get("complete"), False)
        self.assertFalse(self.kept(f"ca{tag}"), "read while running: not kept")
        short_skin, short_k = self.skin(f"a1{tag}", f"sa{tag}")
        gate.set()
        for t in list(src._threads.values()):
            t.join(5)
        res, final = self.build(f"a2{tag}", f"ca{tag}", src)
        self.assertIsNot(res[2].get("complete"), False)
        return short, final, self.kept_files(f"ca{tag}", f"ka{tag}"), short_skin, short_k, self.skin(f"a2{tag}",
                                                                                                    f"sa2{tag}")

    def order_b(self, tag):
        """Only the settled read (its cell read once before, in a build kept elsewhere)."""
        src = source(lambda key, kind: ["feat"])
        src.prefetch([mapcells.CellKey(14, 1, 2)])
        for t in list(src._threads.values()):
            t.join(5)
        res, final = self.build(f"b{tag}", f"cb{tag}", src)
        self.assertIsNot(res[2].get("complete"), False)
        return final, self.kept_files(f"cb{tag}", f"kb{tag}"), self.skin(f"b{tag}", f"sb{tag}")

    def check(self, a, b):
        short, final_a, kept_a, short_skin, short_k, (skin_a, k_a) = a
        final_b, kept_b, (skin_b, k_b) = b
        self.assertTrue(skin_b, "a skin was written")
        self.assertNotEqual(short, final_a, "the table is in the content's bytes: the read matters")
        self.assertEqual(final_a, final_b, "the final content: the same bytes in both orders")
        self.assertEqual(kept_a, kept_b, "the kept copy: the same bytes in both orders")
        self.assertEqual(kept_a, final_b)
        self.assertEqual(skin_a, skin_b, "the skin: the same bytes in both orders")
        self.assertEqual((short_skin, short_k), (skin_b, k_b),
                         "the skin over the content read short of its tables: the same bytes and key as the settled "
                         "one (it reads no props), so keeping it keeps nothing stale")
        self.assertEqual(k_a, k_b)
        names = self.bw.geo_names(self.tile.key)
        ins = [pickle.loads(f[names["inputs"]]) for f in (short, final_b)]
        self.assertNotEqual(ins[0].get("h"), ins[1].get("h"), "the content digest sees the table")
        self.assertEqual(*[pickle.dumps({k: v for k, v in i.items() if k != "h"}) for i in ins],
                         "the skin's inputs (all but the content digest) do not depend on the picnic rows")

    def test_a_then_b(self):
        self.check(self.order_a("1"), self.order_b("1"))

    def test_b_then_a(self):
        b = self.order_b("2")
        self.check(self.order_a("2"), b)


class LiveBudgetTest(unittest.TestCase):
    """Codex r1 P2-2: a geotile whose picnic read never settles (held) is built again by the live tracker (redo) and the
    late route LATE_TRIES times at most per tile, LIVE_LATE on and off (the native scheduler harness of tq294, 20
    simulated minutes): past that it is served as built and not built again this run. Its content is never kept."""

    def run_harness(self, info, live_late):
        import earthd
        import inspect
        import blockworker as bw
        import test_livelate294 as live

        class Harness(live.Harness):
            def road_result(self, fn, args):
                job = inspect.signature(bw.roads_geo).bind(*args).arguments
                k = (job["gx"], job["gy"])
                self.road_builds[k] = self.road_builds.get(k, 0) + 1
                return {"content": ("/v/%d_%d" % k, 1, dict(info, h=1), []) if job["content"] else None,
                        "skin": ("/s/%d_%d" % k, {"h": 1}) if job["skin"] else None, "exact": {}}
        with mock.patch.object(earthd, "LIVE_LATE", live_late):
            h = Harness(n_short=0, unsent_short=0)
            h.run(2400)
        return h

    def test_held_picnic_read_is_bounded_per_tile(self):
        import latework
        for live_late in (False, True):
            base = self.run_harness({}, live_late)              # (dev: the tile built complete, without its tables)
            patch = self.run_harness({"complete": False, "picnic_pending": 1}, live_late)
            other = self.run_harness({"complete": False}, live_late)        # (short of something else: as before)
            counts = [max(h.road_builds.values()) for h in (base, patch, other)]
            print(f"\n[tq532 held picnic read, LIVE_LATE {live_late}] builds per tile over 20 simulated minutes: "
                  f"base {counts[0]}, patch {counts[1]} (LATE_TRIES {latework.LATE_TRIES}), short of "
                  f"something else {counts[2]}", file=sys.stderr)
            self.assertLessEqual(counts[1], latework.LATE_TRIES + 1)
            self.assertTrue(set(patch.road_builds) <= patch.tr.sent, "served as built")
            notes = {}
            for k in patch.server.late.noted:
                notes[k] = notes.get(k, 0) + 1
            print(f"[tq532 held picnic read, LIVE_LATE {live_late}] late-pool notes per tile: "
                  f"{max(notes.values()) if notes else 0}", file=sys.stderr)
            self.assertLessEqual(max(notes.values()) if notes else 0, 1, "noted for the late pool once a tile: its "
                                 "builds there LATE_TRIES at most")
            if not live_late:           # (on: the harness's late pool never answers, its rebuilds wait there for good)
                self.assertFalse(patch.tr.redo, "past the budget: not built again")
                self.assertGreater(counts[2], latework.LATE_TRIES + 1, "the harness rebuilds a short tile: the "
                                   "budget is the picnic reason's alone")

    def test_budget_per_tile_bounded_and_cleared(self):
        import earthd
        import latework
        srv = types.SimpleNamespace()

        def res(**info):
            return {"content": ("/v", 1, dict(info), [])}
        for i in range(latework.LATE_TRIES):
            r = res(complete=False, picnic_pending=1)
            earthd.Server.picnic_budget(srv, 1, 2, r)
            self.assertIs(r["content"][2]["complete"], False, f"try {i + 1}: built again")
        r = res(complete=False, picnic_pending=1)
        earthd.Server.picnic_budget(srv, 1, 2, r)
        self.assertIsNot(r["content"][2]["complete"], False, "past LATE_TRIES: whole for the scheduling")
        self.assertTrue(r["content"][2].get("picnic_spent"))
        self.assertEqual(r["content"][2].get("picnic_try"), latework.LATE_TRIES + 1)
        earthd.Server.picnic_budget(srv, 1, 2, res(h=1))        # (built otherwise: its budget starts again)
        r = res(complete=False, picnic_pending=1)
        earthd.Server.picnic_budget(srv, 1, 2, r)
        self.assertIs(r["content"][2]["complete"], False)
        with mock.patch.object(earthd, "PICNIC_TILES_MAX", 8):
            for t in range(50):
                earthd.Server.picnic_budget(srv, t, 0, res(complete=False, picnic_pending=1))
            self.assertLessEqual(len(srv.picnic_tries), 8, "bounded")


class ReportTest(unittest.TestCase):
    def test_report_counts_pending_tiles(self):
        spec = importlib.util.spec_from_file_location("jobtrace_report_tq532", str(HERE.parent / "tools" /
                                                                                  "jobtrace_report.py"))
        rep = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rep)
        sh = rep._short([{"ev": "picnic_pending", "n": 2, "cells": ["14_5_6", "14_5_7"], "job": "a"},
                         {"ev": "picnic_pending", "n": 1, "cells": ["14_5_8"], "job": "b"}])["short"]
        self.assertEqual((sh["picnic_pending"], sh["picnic_pending_cells"]), (2, 3))
        self.assertEqual(rep._short([]), {})


def _calls(fn_node, attr):
    return [n for n in ast.walk(fn_node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == attr and isinstance(n.func.value, ast.Name) and n.func.value.id == "picnic"]


def _function(path, name, cls=None):
    tree = ast.parse((HERE / path).read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if cls is not None and isinstance(n, ast.ClassDef) and n.name == cls:
            for m in n.body:
                if isinstance(m, ast.FunctionDef) and m.name == name:
                    return m
        if cls is None and isinstance(n, ast.FunctionDef) and n.name == name:
            return n
    raise AssertionError(f"{path}: {name} not found")


class CallSitesTest(unittest.TestCase):
    """Both road tile paths that read picnic rows (blockworker._tile_parts: the anchor tiles and the geotiles' content;
    earthd's in-process Server._roads_tile_here) note the pending cells and fault after the read, outside its try (a
    raise after the read still counts)."""

    def check(self, fn):
        rows, fns, faults = _calls(fn, "rows"), _calls(fn, "osm_fn"), _calls(fn, "pending_fault")
        self.assertEqual((len(rows), len(fns), len(faults)), (1, 1, 1))
        self.assertGreater(faults[0].lineno, rows[0].lineno)
        tries = [t for t in ast.walk(fn) if isinstance(t, ast.Try)
                 and any(n is rows[0] for s in t.body for n in ast.walk(s))]
        self.assertTrue(tries)
        self.assertFalse(any(n is faults[0] for t in tries for n in ast.walk(t)), "outside the read's try")
        return faults[0]

    def test_blockworker(self):
        self.check(_function("blockworker.py", "_tile_parts"))

    def test_earthd(self):
        self.check(_function("earthd.py", "_roads_tile_here", cls="Server"))


class GeotileTest(unittest.TestCase):
    """blockworker's geotile content (the road processes' build, _geo_content -> _tile_parts), the tq515 harness."""

    def setUp(self):
        import test_regional_geotiles as rg
        self.rg = rg.RegionalGeoTest
        self.rg.setUp(self)
        import blockworker
        self.bw = blockworker

    def build(self, folder, cache, osm=None):
        bw = self.bw
        bw._s.cache_dir = str(self.root / cache)
        bw._s.md.picnic_osm = osm
        folder = self.root / folder
        folder.mkdir()
        res = bw._geo_content(self.gx, self.gy, 15, str(folder), '/test', True, False, False, False, 0., None, 'FR',
                              self.profile)
        return res, {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.is_file()}

    def kept(self, cache):
        bw = self.bw
        bw._s.cache_dir = str(self.root / cache)
        folder = self.root / f"kept-{cache}"
        folder.mkdir(exist_ok=True)
        try:
            with mock.patch.object(bw, '_tile_parts', side_effect=AssertionError('not kept')):
                bw._geo_content(self.gx, self.gy, 15, str(folder), '/test', True, False, False, False, 0., None, 'FR',
                                self.profile)
        except AssertionError:
            return False
        return True

    def test_ready_is_kept_with_the_same_bytes(self):
        _, none = self.build("none", "c0")
        src = source(lambda key, kind: picnicsource.features_of([]))
        self.build("warm", "cw", src)           # (its cells' reads started: perhaps in flight at this read)
        for t in list(src._threads.values()):
            t.join(5)
        self.assertTrue(src._threads, "the tile read its picnic cells")
        res, ready = self.build("ready", "c1", src)
        self.assertEqual(ready, none, "ready (no rows): the same bytes as no picnic source")
        self.assertIsNot(res[2].get("complete"), False)
        self.assertTrue(self.kept("c1"))

    def test_pending_is_not_kept_and_counted_and_its_skin_is_not_short(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        src = source(lambda key, kind: gate.wait(10) and picnicsource.features_of([]))
        ef = FakeEf()
        with traced(ef):
            res, files = self.build("pending", "c2", src)
        self.assertTrue(src._threads, "the tile asked for its picnic cells")
        _, none = self.build("none", "c0")
        self.assertEqual(files, none, "the same bytes as dev (no rows): only the keep changes")
        self.assertIs(res[2].get("complete"), False, "short: the late pool builds it again")
        self.assertFalse(self.kept("c2"), "a pending picnic cell at the read: not kept")
        recs = [r for r in ef.lines if r["ev"] == "picnic_pending"]
        self.assertEqual(len(recs), 1)
        self.assertGreaterEqual(recs[0]["n"], 1)
        names = self.bw.geo_names(self.tile.key)
        inputs = pickle.loads(files[names["inputs"]])
        self.assertNotIn("surface_short", inputs, "the skin reads no props: not short for want of picnic rows")
        gate.set()
        for t in list(src._threads.values()):
            t.join(5)
        res2, files2 = self.build("again", "c2", src)
        self.assertEqual(files2, none)
        self.assertIsNot(res2[2].get("complete"), False, "the read ended: the rebuild is clean")
        self.assertTrue(self.kept("c2"))

    def test_the_content_says_when_it_is_short_of_picnic_tables_alone(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        src = source(lambda key, kind: gate.wait(10) and picnicsource.features_of([]))
        res, _ = self.build("pending", "c5", src)
        self.assertEqual(res[2].get("picnic_pending"), 1, "short of its picnic cells alone: the parent's budget")
        gate.set()
        for t in list(src._threads.values()):
            t.join(5)
        res, _ = self.build("again", "c5", src)
        self.assertNotIn("picnic_pending", res[2])

    def test_a_skin_only_fallback_keeps_its_skin(self):
        """Codex r1 P2-3: a skin-only job with no kept skin and no inputs file builds the content on the way
        (_skin_inputs): the content's picnic fault is the content's (not kept), the whole skin is kept."""
        import os
        gate = threading.Event()
        self.addCleanup(gate.set)
        src = source(lambda key, kind: gate.wait(10) and picnicsource.features_of([]))
        bw = self.bw
        bw._s.cache_dir = str(self.root / "c6")
        bw._s.md.picnic_osm = src
        folder = self.root / "skinonly"
        folder.mkdir()
        built = []

        def content():
            built.append(1)
            return bw._geo_content(self.gx, self.gy, 15, str(folder), '/test', True, False, False, False, 0., None,
                                   'FR', self.profile)
        ckey = bw._geo_content_key(self.tile.key, 15, True, False, False, False, 0., None, 'FR',
                                   pole_profile=self.profile, models_dir=os.path.dirname(str(folder)))
        lat, lon = self.tile.frame.lat0, self.tile.frame.lon0
        with revisit.scope() as job:
            res = bw._geo_skin(1, lat, lon, 15, self.gx, self.gy, str(folder), '/test', True, 0., 1 / 32, content, ckey)
        self.assertEqual(built, [1], "the content built on the way")
        self.assertFalse(self.kept("c6"), "the content read its picnic cell while it was read: not kept")
        self.assertIsNot(res[1].get("complete"), False, "the skin is whole")
        k = bw._skin_key(ckey, lat, lon, 15, True, 0., 1 / 32)
        self.assertIsNotNone(revisit.load(str(self.root / "c6"), "rskin", k), "the skin kept")
        self.assertEqual((job.n, job.lidar), (0, 0), "nothing short reached the job's scope through the skin")

    def test_a_skin_only_fallback_still_takes_the_contents_other_faults(self):
        import os
        bw = self.bw
        bw._s.cache_dir = str(self.root / "c7")
        bw._s.md.picnic_osm = None
        folder = self.root / "skinonly2"
        folder.mkdir()
        real = bw._tile_parts

        def short_parts(*a, **k):
            revisit.fault()             # (a short input of the content's: its skin inputs say so, surface_short)
            return real(*a, **k)

        def content():
            return bw._geo_content(self.gx, self.gy, 15, str(folder), '/test', True, False, False, False, 0., None,
                                   'FR', self.profile)
        ckey = bw._geo_content_key(self.tile.key, 15, True, False, False, False, 0., None, 'FR',
                                   pole_profile=self.profile, models_dir=os.path.dirname(str(folder)))
        lat, lon = self.tile.frame.lat0, self.tile.frame.lon0
        with mock.patch.object(bw, "_tile_parts", short_parts):
            res = bw._geo_skin(1, lat, lon, 15, self.gx, self.gy, str(folder), '/test', True, 0., 1 / 32, content,
                               ckey)
        self.assertIs(res[1].get("complete"), False, "a content short of anything else: the skin is short too")
        k = bw._skin_key(ckey, lat, lon, 15, True, 0., 1 / 32)
        self.assertIsNone(revisit.load(str(self.root / "c7"), "rskin", k))

    def test_a_failed_read_is_kept_as_before(self):
        src = source(lambda key, kind: None)
        res, files = self.build("failed", "c3", src)
        for t in list(src._threads.values()):
            t.join(5)
        # (the first build may still find the read in flight: build again once it ended)
        res, files = self.build("failed2", "c4", src)
        _, none = self.build("none", "c0")
        self.assertEqual(files, none)
        self.assertTrue(self.kept("c4"), "the read failed: kept without picnics, as dev (bounded: no rebuild loop)")


if __name__ == "__main__":
    unittest.main()
