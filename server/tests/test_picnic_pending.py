"""tq532 (policy ii, the user's ruling on tq520 U4): a road tile whose OSM picnic cells were asked for without waiting
(picnicsource.Source.cells(wait=False)) and were still being read at that read is not kept (revisit.fault: the
"publish only clean" rule of every short input), and the job trace counts it ("picnic_pending"). A read that ended
(features, failed, the file down) is not pending: such a tile is kept as before, the same bytes. The skin of a
geotile whose content was short only of picnic tables is not made short by it (it reads no props). Option B
(design2): such a content is not kept but whole for the scheduling from its first build (info "picnic_pending", no
"complete" False): live builds are dev's; the only retry is the late pool (LATE_TRIES, keeps only a clean build)."""
import ast
import importlib.util
import pickle
import sys
import threading
import types
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(Path(__file__).resolve().parent)]

import jobtrace  # noqa: E402
import latework  # noqa: E402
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

    def test_a_failed_file_is_asked_again_after_a_delay(self):
        """One failed read left every later cell of the server's run without its tables."""
        now, asked, ok = [1000.0], [], [False]

        def version(kind):
            asked.append(kind)
            if not ok[0]:
                raise OSError("no answer")
            return "etag", object()
        src = source(None)
        del src._cell                       # (the real one)
        src.clock, src._version, src._cells = (lambda: now[0]), version, {}
        src._query = lambda remote, bounds, kind: []
        k = Key()
        k.bounds = lambda: (0.0, 0.0, 1.0, 1.0)

        def read():
            src.prefetch([k])
            for t in list(src._threads.values()):
                t.join(5)
        with mock.patch.multiple(picnicsource, _rows_load=lambda *a: None, _rows_save=lambda *a: None), \
                mock.patch("cip.any_reader", return_value=None), mock.patch("cip.side_json", return_value=None):
            read()
            self.assertEqual((len(asked), src._ready), (1, {}))
            now[0] += picnicsource.DOWN_S - 1
            read()
            self.assertIsNone(src._cell(k, "demand"))
            self.assertEqual(len(asked), 1, "not asked again within the delay")
            now[0] += 2
            read()
            self.assertEqual(len(asked), 2, "asked again after it")
            now[0] += picnicsource.DOWN_S - 1
            read()
            self.assertEqual(len(asked), 2, "a second failure starts the delay anew")
            now[0] += 2
            ok[0] = True
            read()
            self.assertEqual((len(asked), list(src._ready)), (3, [(14, 1, 2)]))
            read()
            self.assertEqual(len(asked), 3, "read: not asked again")

    def test_a_tile_built_while_the_file_is_down_is_kept_only_until_it_is_asked_again(self):
        """The review of dev-batch-1227g: one failed read, and the tiles of the next ten minutes were kept without their
        tables for good. Not pending: the late pool built each of them three times more, for an offline player too."""
        import tempfile
        now, wall, ok, built = [1000.0], [1.8e9], [False], []

        def read(key, kind):
            if ok[0]:
                return ["tables"]
            src._failed()
        src = source(read)
        src.clock = lambda: now[0]
        k = Key()

        def visit(folder):
            """A road tile's: from the kept ones, else built (its picnic cells asked as there) and kept if it may be."""
            got = revisit.load(folder, "roads", "k")
            if got is not None:
                return got[1]["tables"]
            built.append(now[0])
            src.prefetch([k])
            for t in list(src._threads.values()):
                t.join(5)
            pend = []
            with revisit.scope() as f:
                tables = src.cells([k], wait=False, pending=pend)
                picnic.pending_fault(pend)
            self.assertEqual(pend, [], "no late builds for it")
            keep, until = f.kept_until()
            if keep:
                revisit.store(folder, "roads", "k", {"a.json": b"{}"}, {"tables": tables}, until=until)
            return tables

        def later(s):
            now[0] += s
            wall[0] += s
        with tempfile.TemporaryDirectory() as d, mock.patch("time.time", lambda: wall[0]), \
                mock.patch.object(revisit, "ON", True):
            self.assertEqual(visit(d), [], "the read failed")
            later(5)
            other = Key(14, 1, 3)               # (a tile whose cell was never asked: no read while down)
            with revisit.scope() as f:
                self.assertEqual(src.cells([other], wait=False, pending=[]), [])
            self.assertEqual(f.kept_until(), (True, wall[0] + picnicsource.DOWN_S - 5))
            later(5)
            self.assertEqual((visit(d), len(built)), ([], 1), "offline: the same tile is not built again and again")
            later(picnicsource.DOWN_S)
            self.assertEqual((visit(d), len(built)), ([], 2), "asked again, failed again")
            ok[0] = True
            later(picnicsource.DOWN_S + 1)
            self.assertEqual((visit(d), len(built)), ([["tables"]], 3), "with its tables")
            later(10 * picnicsource.DOWN_S)
            self.assertEqual((visit(d), len(built)), ([["tables"]], 3), "and kept")

    def test_the_wide_rows_failed_or_down_are_pending(self):
        # (PR #1154's review: with the local points of interest on, a tile built without the file's rows was kept)
        for down in (False, True):
            src, k, pend = source(lambda key, kind: None), Key(), []
            src.wide, src._down = True, down
            src.prefetch([k])
            for t in src._threads.values():
                t.join(5)
            self.assertEqual(src.cells([k], wait=False, pending=pend), [])
            self.assertEqual(pend, [k], f"down {down}: not kept")
        src, pend = source(lambda key, kind: ["feats"]), []
        src.wide = True
        src.prefetch([k])
        src._threads[(14, 1, 2)].join(5)
        self.assertEqual((src.cells([k], wait=False, pending=pend), pend), ([["feats"]], []))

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
        self.assertIsNot(res[2].get("complete"), False, "whole for the scheduling (tq532 B)")
        self.assertEqual(res[2].get("picnic_pending"), 1)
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


def _sched_info(info):
    """The parts of a content result's info the scheduling reads ("complete") or this change sets ("picnic_*")."""
    return {k: v for k, v in (info or {}).items() if k == "complete" or k.startswith("picnic")}


def _worker_infos(t):
    """The real worker's (blockworker._geo_content, GeotileTest's harness, set up on t) content info per result class:
    C = a settled read (clean), P = a read while the picnic cell is still being read (short of it alone), S = another
    fault beside it (short of something else). -> {"C", "P", "S"} with only the scheduling's parts (_sched_info)."""
    ready = source(lambda key, kind: picnicsource.features_of([]))
    ready.prefetch([mapcells.CellKey(14, 1, 2)])
    for th in list(ready._threads.values()):
        th.join(5)
    gate = threading.Event()
    t.addCleanup(gate.set)
    held = source(lambda key, kind: gate.wait(30) and picnicsource.features_of([]))
    real = t.bw._tile_parts

    def short_parts(*a, **k):
        revisit.fault()
        return real(*a, **k)
    c, _ = GeotileTest.build(t, "w-c", "wc", ready)
    p, _ = GeotileTest.build(t, "w-p", "wp", held)
    with mock.patch.object(t.bw, "_tile_parts", short_parts):
        s, _ = GeotileTest.build(t, "w-s", "ws", held)
    out = {"C": _sched_info(c[2]), "P": _sched_info(p[2]), "S": _sched_info(s[2])}
    t.assertTrue(out["P"].get("picnic_pending"), out)
    t.assertIs(out["S"].get("complete"), False, out)
    t.assertIsNot(out["C"].get("complete"), False, out)
    return out


def _cyc(s):
    return lambda i: s[i % len(s)]


def _then(s, rest):
    return lambda i: s[i] if i < len(s) else rest


def _redo_all(h):
    """A forced redo of every tile (a drop / swap / re-entry): the tracker builds them all again."""
    h.tr.redo |= set(h.road_builds)
    h.tr.retry = {}


def _forget(h):
    """Any per-tile picnic state the server holds forgotten (tip 5ec61bbd9's Server.picnic_tries; B: none)."""
    h.server.__dict__.pop("picnic_tries", None)


def _forget_after(n):
    def hook(h, k, i):
        if i == n and not getattr(h, "forgot", False):      # (before the (n+1)-th result of the first tile built)
            h.forgot = True
            _forget(h)
    return hook


# tq532 design2 section 5: (row, sequence of result classes by build index of a tile, options)
SCHED_ROWS = [
    ("1 P xN (held read)", _cyc("P"), {}),
    ("2 S xN (lidar only, control)", _cyc("S"), {}),
    ("3 alt S,P (Codex r2 witness)", _cyc("SP"), {}),
    ("4 alt P,S", _cyc("PS"), {}),
    ("5 S,S,S then P xN", _then("SSS", "P"), {}),
    ("6 P,P then C (settles)", _then("PP", "C"), {}),
    ("7a two orders: P then C", _then("P", "C"), {}),
    ("7b two orders: C only", _cyc("C"), {}),
    ("8 P,S,C", _then("PS", "C"), {}),
    ("9 P x4 then S xN", _then("PPPP", "S"), {}),
    ("10 C, forced redo at 10 min, then P xN", _then("C", "P"), {"mid": _redo_all}),
    ("11 P xN, forced redo at 10 min", _cyc("P"), {"mid": _redo_all}),
    ("12 P xN, per-tile state cleared at 10 min", _cyc("P"), {"mid": _forget}),
    ("13a P xN, per-tile state lost after 2 results", _cyc("P"), {"hook": _forget_after(2)}),
    ("13b P xN, per-tile state lost after 3 results", _cyc("P"), {"hook": _forget_after(3)}),
    ("14 P xN, a cap of 2 < 3 tiles", _cyc("P"), {"cap": 2}),
    ("15 alt S,P, a cap of 2", _cyc("SP"), {"cap": 2}),
]
SCHED_MODES = ("LIVE_LATE off", "LIVE_LATE on, late pool never answers", "LIVE_LATE on, late pool answers")


def _sched_run(infos, seq, mode, cap=None, mid=None, hook=None, poses=2400):
    """The tq294 native-scheduler harness (real GeoTracker, fast._ef.road_geo, real Server.build_roads_geo), 3 tiles,
    poses x 0.5 s; each tile's i-th result has the info of class seq(i). -> what the scheduling did: builds per
    tile, late-pool notes per tile, tiles left in redo, tiles waiting in the late route for good, late-route submits."""
    import collections
    import contextlib
    import earthd
    import inspect
    import blockworker as bw
    import test_livelate294 as live
    answer = mode == SCHED_MODES[2]

    class H(live.Harness):
        def road_result(self, fn, args):
            job = inspect.signature(bw.roads_geo).bind(*args).arguments
            k = (job["gx"], job["gy"])
            i = self.road_builds.get(k, 0)
            self.road_builds[k] = i + 1
            if hook:
                hook(self, k, i)
            return {"content": ("/v/%d_%d" % k, 1, dict(infos[seq(i)], h=1), []) if job["content"] else None,
                    "skin": ("/s/%d_%d" % k, {"h": 1}) if job["skin"] else None, "exact": {}}

        def submit(self, aid, gx, gy, content, skin, make):
            if not answer:
                return super().submit(aid, gx, gy, content, skin, make)
            outer = Future()

            def fake(fut, timeout, waited=None, *, abandon=None, pool=None, what=None):
                return fut.result()
            with mock.patch.object(earthd.poolsmod, "result_running", fake):
                res = earthd.Server.build_roads_geo(self.server, aid, gx, gy, content, skin, make)
            self.due.append((outer, res))
            return outer
    with contextlib.ExitStack() as st:
        st.enter_context(mock.patch.object(earthd, "LIVE_LATE", mode != SCHED_MODES[0]))
        if cap is not None:     # (tip 5ec61bbd9's cap; B has none: create=True, read by nothing)
            st.enter_context(mock.patch.object(earthd, "PICNIC_TILES_MAX", cap, create=True))
        h = H(n_short=0, unsent_short=0)
        if answer:
            h.late_pool = h.server.late_pool = live._Pool("late", h.road_result)
        if mid:
            h.run(poses // 2)
            mid(h)
            h.run(poses - poses // 2)
        else:
            h.run(poses)
    return {"builds": dict(sorted(h.road_builds.items())),
            "notes": dict(sorted(collections.Counter(h.server.late.noted).items())),
            "redo": sorted(h.tr.redo & set(h.road_builds)), "never": sorted(h.never),
            "late_submits": len(h.late_pool.calls)}


class SchedulingMatrixTest(unittest.TestCase):
    """tq532 B (design2 sections 4-5): a content short of its picnic cells alone (P) is not kept but whole for the
    scheduling from its first build, so the live builds per tile, the late-pool notes, the redo set and the late route
    are dev's in every sequence: dev = the same code with P answered as dev's worker did (the clean result C: dev's
    worker had no picnic fault). The result infos are the real worker's (_worker_infos). Tip 5ec61bbd9 (the budget)
    differs with LIVE_LATE off in rows 1, 3-6, 7a, 8-15 (builds per tile: row 1 4 against dev's 1, row 3 15 against
    2, row 5 7 against 4)."""

    def setUp(self):
        GeotileTest.setUp(self)
        self.infos = _worker_infos(self)
        self.dev = dict(self.infos, P=self.infos["C"])

    def test_builds_per_tile_are_devs_in_every_row(self):
        for mode in SCHED_MODES:
            for name, seq, kw in SCHED_ROWS:
                with self.subTest(mode=mode, row=name):
                    dev = _sched_run(self.dev, seq, mode, **kw)
                    got = _sched_run(self.infos, seq, mode, **kw)
                    self.assertEqual(got, dev)
                    if name.startswith("2 ") and mode == SCHED_MODES[0]:
                        self.assertGreater(min(dev["builds"].values()), latework.LATE_TRIES + 1,
                                           "the control: the harness rebuilds a short tile")

    def test_restart_two_runs_share_nothing(self):
        """Row 16: two runs (a server restart), nothing shared: each is dev's."""
        for mode in SCHED_MODES[::2]:
            dev = _sched_run(self.dev, _cyc("P"), mode)
            for run in (1, 2):
                with self.subTest(mode=mode, run=run):
                    self.assertEqual(_sched_run(self.infos, _cyc("P"), mode), dev)

    def test_concurrent_results_add_no_state(self):
        """Row 17: 8 threads x 50 P results of one tile through Server.build_roads_geo: every result is passed on as
        the worker made it (nothing counted, nothing added), each noted for the late pool as dev notes it, and the
        server holds nothing more than with dev's answers."""
        import earthd
        import test_livelate294 as live

        def run(info):
            late = live._Late()
            srv = live._server(road_answer=lambda fn, args: {"content": ("/v", 1, dict(info, h=1), []),
                                                             "skin": None, "exact": {}}, late=late)
            before, got = set(vars(srv)), []

            def fake(fut, timeout, waited=None, *, abandon=None, pool=None, what=None):
                return fut.result()

            def work():
                for _ in range(50):
                    got.append(earthd.Server.build_roads_geo(srv, 1, *live.KEY, True, False))
            with mock.patch.object(earthd.poolsmod, "result_running", fake):
                ts = [threading.Thread(target=work) for _ in range(8)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join(30)
            return got, late.noted, set(vars(srv)) - before
        got, notes, added = run(self.infos["P"])
        dev_got, dev_notes, dev_added = run(self.dev["P"])
        self.assertEqual(len(got), 400)
        self.assertTrue(all(r["content"][2] == dict(self.infos["P"], h=1) for r in got), "nothing set on a result")
        self.assertEqual(len(notes), len(dev_notes), "noted as dev notes")
        self.assertEqual(added, dev_added, "no per-tile state on the server")


class LateRetryTest(unittest.TestCase):
    """tq532 B: the only retry of a content short of its picnic cells alone is the late pool (latework.LateWork, real
    queue and retry rule; its build the real blockworker.prebuild_geo, True when it left the content kept, as
    earthd.Server.late_build says for a geotile): a read that never settles is built LATE_TRIES times and given up,
    nothing kept; a settled read is built once and kept; one that settles between tries is kept at the next try."""

    def setUp(self):
        GeotileTest.setUp(self)
        self.bw._s.cache_dir = str(self.root / "late")
        self.ckey = self.bw._geo_content_key(self.tile.key, 15, True, False, False, False, 0., None, 'FR',
                                             pole_profile=self.profile, models_dir=str(self.root))
        self.builds = []

    def build(self, k, after=None):
        got = self.bw.prebuild_geo(k[1], k[2], 15, str(self.root / "scratch"), True, False, False, False, 0., None,
                                   'FR', '/test', pole_profile=self.profile)
        self.builds.append(got)
        if after:
            after()
        return bool(got)

    def kept(self, k=None):
        return revisit.has(self.bw._s.cache_dir, "roadsg", self.ckey)

    def drive(self, src, after=None):
        """Note the tile and run the queue to its end, one item at a time (no thread: LATE_RETRY_S 0)."""
        self.bw._s.md.picnic_osm = src
        lw = latework.LateWork(lambda k: self.build(k, after), self.kept, lambda k: [], None)
        lw.start = lambda: None
        with mock.patch.object(latework, "LATE_RETRY_S", 0.0), mock.patch.object(latework, "ON", True):
            lw.note(self.gx, self.gy)
            for _ in range(4 * latework.LATE_TRIES):
                with lw.cv:
                    if not lw.q:
                        break
                    k = lw._pick()
                    tries = lw.q[k][0] if k is not None else None
                if k is not None:
                    lw._one(k, tries)
        self.assertFalse(lw.q, "the queue ran out")
        return lw

    def held(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        return gate, source(lambda key, kind: gate.wait(30) and picnicsource.features_of([]))

    def test_a_read_that_never_settles_is_built_late_tries_times_and_given_up(self):
        _, src = self.held()
        lw = self.drive(src)
        self.assertEqual(len(self.builds), latework.LATE_TRIES)
        self.assertEqual((lw.stats["short"], lw.stats["given_up"], lw.stats["kept"]), (latework.LATE_TRIES, 1, 0))
        self.assertFalse(self.kept(), "never kept while pending")

    def test_a_settled_read_is_built_once_and_kept(self):
        src = source(lambda key, kind: picnicsource.features_of([]))
        src.prefetch([mapcells.CellKey(14, 1, 2)])
        for t in list(src._threads.values()):
            t.join(5)
        lw = self.drive(src)
        self.assertEqual(len(self.builds), 1)
        self.assertEqual((lw.stats["kept"], lw.stats["short"]), (1, 0))
        self.assertTrue(self.kept())

    def test_a_read_settling_between_tries_is_kept_at_the_next(self):
        gate, src = self.held()

        def settle():
            gate.set()
            for t in list(src._threads.values()):
                t.join(5)
        lw = self.drive(src, after=settle)
        self.assertEqual(len(self.builds), 2)
        self.assertIsNone(self.builds[0], "pending: not kept")
        self.assertIsNotNone(self.builds[1])
        self.assertEqual((lw.stats["short"], lw.stats["kept"]), (1, 1))
        self.assertTrue(self.kept())


class AnchorRoadsKindTest(unittest.TestCase):
    """The anchor "roads" kind (blockworker._revisit_tile, whose _roads_tile reads picnic rows in _tile_parts): a tile
    built while its picnic cells are read is returned as built and not kept, built once (no retry of its own, as dev);
    built again with the cells settled it is kept, and read back from the cache after."""

    def setUp(self):
        GeotileTest.setUp(self)
        self.bw._s.cache_dir = str(self.root / "roads")
        self.out = self.root / "out"
        self.out.mkdir()
        self.k = revisit.key("roads", "tq532-anchor-roads-test")

    def call(self, pending):
        builds = []
        name = "roads_1_3_4.json"

        def build():
            builds.append(1)
            (self.out / name).write_text("{}", encoding="utf-8")
            picnic.pending_fault([Key()] if pending else [])
            return ("/test/" + name, 0, [])
        res = self.bw._revisit_tile("roads", self.k, 1, 3, 4, str(self.out), "/test", name, build,
                                    lambda r: {"n": 0}, lambda path, extra: (path, 0, []))
        return res, builds

    def test_pending_not_kept_returned_built_once(self):
        res, builds = self.call(True)
        self.assertEqual((res[0], builds), ("/test/roads_1_3_4.json", [1]))
        self.assertIsNone(revisit.load(self.bw._s.cache_dir, "roads", self.k), "not kept")
        res, builds = self.call(False)
        self.assertEqual(builds, [1], "built again (not kept): now settled")
        self.assertIsNotNone(revisit.load(self.bw._s.cache_dir, "roads", self.k), "kept")
        res, builds = self.call(False)
        self.assertEqual(builds, [], "read from the cache")


class StructureTest(unittest.TestCase):
    """tq532 B: no per-tile picnic budget anywhere on the server: Server.build_roads_geo notes every content result for
    the late pool as dev did (unconditionally under `if content and late is not None`), and no budget name is left."""

    def test_no_budget_names(self):
        for f in ("earthd.py", "blockworker.py", "roads.py", "latework.py"):
            text = (HERE / f).read_text(encoding="utf-8")
            for name in ("picnic_budget", "PICNIC_TILES_MAX", "_PICNIC_LOCK", "picnic_tries", "picnic_try",
                         "picnic_spent"):
                self.assertNotIn(name, text, f"{f}: {name}")

    def test_build_roads_geo_notes_as_dev(self):
        fn = _function("earthd.py", "build_roads_geo", cls="Server")
        self.assertNotIn("picnic", ast.unparse(fn), "build_roads_geo knows nothing of picnics")
        want = ast.dump(ast.parse("content and late is not None", mode="eval").body)
        notes = []
        for n in ast.walk(fn):
            if isinstance(n, ast.If) and ast.dump(n.test) == want:
                notes += [c for c in n.body if isinstance(c, ast.Expr) and isinstance(c.value, ast.Call)
                          and isinstance(c.value.func, ast.Attribute) and c.value.func.attr == "note"
                          and ast.unparse(c.value) == "late.note(gx, gy)"]
        self.assertEqual(len(notes), 1, "late.note(gx, gy) alone under `if content and late is not None`")
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "note"]
        self.assertEqual(len(calls), 1)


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
        # (localpoi.rows reads the same source after picnic.rows, its cells on the same list)
        self.assertEqual((len(rows), len(fns), len(faults)), (1, 2, 1))
        self.assertEqual([ast.unparse(f) for f in fns], ["picnic.osm_fn(osm, pend)"] * 2)
        self.assertEqual(ast.unparse(faults[0]), "picnic.pending_fault(pend)")
        self.assertGreater(faults[0].lineno, max(f.lineno for f in [*rows, *fns]))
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
        self.assertIsNot(res[2].get("complete"), False, "whole for the scheduling: no live rebuild for it (tq532 B)")
        self.assertEqual(res[2].get("picnic_pending"), 1, "marked: the late pool builds it again (not kept)")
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
        self.assertEqual(res[2].get("picnic_pending"), 1, "short of its picnic cells alone: marked (not kept, whole "
                         "for the scheduling)")
        gate.set()
        for t in list(src._threads.values()):
            t.join(5)
        res, _ = self.build("again", "c5", src)
        self.assertNotIn("picnic_pending", res[2])

    def test_a_rock_face_waiting_for_its_photo_leaves_the_rest_whole(self):
        """The near rock coloured before its photo was on disk (sheerrock._photo_wait): the content is not kept and the
        late pool makes it again, with no live rebuild and a whole skin; once the photo is there it is kept."""
        import cliffsettings
        import sheerrock
        early = [True]

        def wall(*a):
            if early:
                revisit.fault(here=True)
                a[-2].append(1)
        with mock.patch.object(cliffsettings, "SETTINGS", cliffsettings.CliffSettings(projected=True)), \
                mock.patch.object(sheerrock, "tile_mesh", wall):
            res, files = self.build("grey", "c20")
            self.assertIsNot(res[2].get("complete"), False)
            self.assertEqual((res[2].get("photo_pending"), res[2].get("picnic_pending")), (1, None))
            self.assertEqual(self.bw._picnic_pending_of(res), 1, "not the skin's fault either")
            self.assertNotIn("surface_short", pickle.loads(files[self.bw.geo_names(self.tile.key)["inputs"]]))
            self.assertFalse(self.kept("c20"))
            early.clear()
            res, _ = self.build("coloured", "c20")
            self.assertNotIn("photo_pending", res[2])
            self.assertTrue(self.kept("c20"))

    def test_a_rock_face_without_any_photo_leaves_the_skin_without_an_end(self):
        """The grey rock where no source has a photo is the answer for a day (sheerrock._photo_wait): the content is
        kept until then, the road skin, which does not read it, without an end."""
        import os
        import time
        import cliffsettings
        import sheerrock
        bw, ends = self.bw, {}
        end = time.time() + 1000.
        bw._s.cache_dir = str(self.root / "c21")
        bw._s.md.picnic_osm = None
        folder = self.root / "nophoto"
        folder.mkdir()
        store = revisit.store

        def stored(cache_dir, kind, k, *a, until=None, **kw):
            ends[kind] = until
            return store(cache_dir, kind, k, *a, until=until, **kw)

        def content():
            return bw._geo_content(self.gx, self.gy, 15, str(folder), '/test', True, False, False, False, 0., None,
                                   'FR', self.profile)
        lat, lon = self.tile.frame.lat0, self.tile.frame.lon0
        with mock.patch.object(cliffsettings, "SETTINGS", cliffsettings.CliffSettings(projected=True)), \
                mock.patch.object(sheerrock, "tile_mesh", lambda *a: a[-1].append(end)), \
                mock.patch.object(revisit, "store", stored):
            ckey = bw._geo_content_key(self.tile.key, 15, True, False, False, False, 0., None, 'FR',
                                       pole_profile=self.profile, models_dir=os.path.dirname(str(folder)))
            with revisit.scope() as job:
                bw._geo_skin(1, lat, lon, 15, self.gx, self.gy, str(folder), '/test', True, 0., 1 / 32, content, ckey)
        self.assertEqual(ends["roadsg"], end)
        self.assertIsNone(ends["rskin"], "the skin is kept, without the rock's end")
        self.assertEqual(job.kept_until(), (True, None))
        inputs = (folder / bw.geo_names(self.tile.key)["inputs"]).read_bytes()
        self.assertNotIn("surface_until", pickle.loads(inputs))

    def test_picnic_and_another_fault_is_short_as_before(self):
        """A content short of its picnic cells AND of something else is short (class S): "complete" False, no
        picnic_pending marker, not kept: dev's scheduling for the other fault."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        src = source(lambda key, kind: gate.wait(10) and picnicsource.features_of([]))
        real = self.bw._tile_parts

        def short_parts(*a, **k):
            revisit.fault()
            return real(*a, **k)
        with mock.patch.object(self.bw, "_tile_parts", short_parts):
            res, _ = self.build("mixed", "c8", src)
        self.assertTrue(src._threads, "the tile asked for its picnic cells")
        self.assertIs(res[2].get("complete"), False)
        self.assertNotIn("picnic_pending", res[2])
        self.assertFalse(self.kept("c8"))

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
