"""tq449 slice 2 / tq457, instrumentation only (BNGE_JOBTRACE): every pool future's wait named (revisit.bind ->
jobtrace.bound_wait, gradesep's neighbour cells as f_gradesep_cells), the places a plan's faults were said (the plan
record's sites), short plans' readers (plan_read), memory sheds (shed) and the stack dumps past faulthandler's cap.
Off: every new call sits behind a test of jobtrace.ON, nothing is recorded, no dict grows and the faults count as
before (the off-path guard)."""
import ast
import importlib.util
import sys
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import budget  # noqa: E402
import grading  # noqa: E402
import gradesep  # noqa: E402
import jobtrace  # noqa: E402
import mapcells  # noqa: E402
import netfetch  # noqa: E402
import revisit  # noqa: E402
import roadz  # noqa: E402
import stackdump  # noqa: E402

_spec = importlib.util.spec_from_file_location("test_jobtrace_cpu_glue", str(Path(__file__).with_name(
    "test_jobtrace_cpu.py")))
_cpu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_cpu)
FakeEf, Traced, _guarded = _cpu.FakeEf, _cpu.Traced, _cpu._guarded

NEW_HOOKS = {"bound_wait", "fault_sites", "fut_kind", "plan_read", "standin", "shed", "stacks_more", "take_sites",
             "wfs_get", "net_try"}
KEY = (14, 5, 6)
FR = mapcells.CellKey(14, 8250, 5630)       # (a cell in France: roadz's "ign" source)


class Transport:
    """netfetch's transport answering from a list (the last repeats; an exception instance raised), its calls kept."""

    def __init__(self, *steps):
        self.steps, self.calls = list(steps), []

    def request(self, url, headers, timeout):
        self.calls.append((url, timeout))
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, BaseException):
            raise step
        return step


def wfs(*steps):
    """(a roadz.RoadZ with only what _ign reads, its transport) over a real netfetch.Fetcher (no sleeps)."""
    tr = Transport(*steps)
    rz = roadz.RoadZ.__new__(roadz.RoadZ)
    rz._lock = threading.Lock()
    rz.stats = {"requests": 0, "bytes": 0}
    rz.fetcher = netfetch.Fetcher(sleep=lambda s: None, transport=tr)
    return rz, tr


EMPTY = (200, {"Content-Type": "application/json"}, b'{"type": "FeatureCollection", "features": []}')
BUSY = (503, {}, b"busy")


def planner(short=(), stage_short=(), shared=None):
    """A grading._Planner with only what _cell_plans / _plan_cell read (the off test's stub, test_jobtrace_cpu)."""
    g = grading._Planner.__new__(grading._Planner)
    g.lock = threading.Lock()
    g.cells, g.stages, g.keeps, g.covers, g.opens, g.dgcells = {}, {}, {}, {}, {}, {}
    g.failed, g.short, g.stage_short, g._road_stages = {}, set(short), set(stage_short), {}
    g.key_locks, g.store, g.shared = {}, None, shared
    g._dg_local = threading.local()
    g._cell_deck_patches = lambda k: []
    g._stack_entry = lambda k, dg: None
    g._make_cell = lambda k: ([], [], [], [], None)
    return g


class Shared:
    """Another process's plans of every cell, made short."""

    def has(self, key):
        return True

    def claim(self, key):
        return ([], [], [], [], None), False

    def is_short(self, key):
        return True

    def known_complete(self, key):
        return False


def neighbours_md(delay=0.05):
    class Cell:
        layers = {"roads": "R"}

    class MD:
        def cell(self, k, layers=(), kind=""):
            time.sleep(delay)
            return Cell()
    return MD()


def scenario():
    """The same work off and on: (faults said in total, the build's n, its faults' Build). A bound future taken in a
    build scope, two faults said in it and one in its pool task, a short plan read, a shed."""
    f0 = revisit.faults()
    with revisit.scope() as b:
        with ThreadPoolExecutor(1) as ex:
            fn, own = revisit.task(lambda: revisit.fault(here=True) or 7)
            fut = revisit.bind(ex.submit(fn), own)
            assert fut.result() == 7
        revisit.fault(here=True)
        revisit.fault(here=True)
        revisit.carry(2, 1)
        g = planner(short={KEY})
        g.cells[KEY] = []
        g._cell_plans(KEY)
    return revisit.faults() - f0, b.n, b


class OffPathTest(unittest.TestCase):
    """The off-path guard: the trace off, the new code paths do nothing."""

    def test_every_new_call_is_behind_the_flag(self):
        """Each call of a new hook in the server's modules sits in an `if jobtrace.ON` branch or the traced arm of a
        conditional expression; budget's (no import of the trace) tests the loaded module's flag first."""
        found = []
        for f in sorted(HERE.glob("*.py")):
            if f.name == "jobtrace.py":
                continue
            src = f.read_text(encoding="utf-8")
            if "jobtrace" not in src:
                continue
            stack = []

            def visit(n):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in NEW_HOOKS
                        and isinstance(n.func.value, ast.Name) and n.func.value.id == "jobtrace"):
                    found.append(f"{f.name}:{n.lineno}:{n.func.attr}")
                    self.assertTrue(_guarded(n, stack), f"{f.name}:{n.lineno}: jobtrace.{n.func.attr} not behind "
                                                        "jobtrace.ON")
                stack.append(n)
                for c in ast.iter_child_nodes(n):
                    visit(c)
                stack.pop()
            visit(ast.parse(src))
        hooks = {x.split(":")[0] + ":" + x.split(":")[2] for x in found}
        for want in ("revisit.py:fut_kind", "revisit.py:bound_wait", "revisit.py:fault_sites", "grading.py:plan_read",
                     "mapdata.py:standin", "stackdump.py:stacks_more", "revisit.py:take_sites", "roadz.py:wfs_get",
                     "netfetch.py:net_try"):
            self.assertIn(want, hooks, found)
        src = (HERE / "budget.py").read_text(encoding="utf-8")
        self.assertIn('jt = sys.modules.get("jobtrace")\n    if jt is not None and jt.ON:', src)
        self.assertIn("jobtrace.fut_result(\"f_gradesep_cells\"", (HERE / "gradesep.py").read_text(encoding="utf-8"))

    def test_off_records_nothing_and_counts_the_same(self):
        """Off: the hooks patched to raise are never called, no record is made, no Build or task gets the trace's
        slot, no registry grows; the faults count as with the trace on."""
        called = []

        def boom(*a, **k):
            called.append(a)
            raise AssertionError("called with the trace off")
        self.assertFalse(jobtrace.ON)
        ef = FakeEf()
        names = ("bound_wait", "fault_sites", "fut_kind", "plan_read", "standin", "shed", "stacks_more", "fut_result",
                 "_into", "_blocked", "take_sites", "wfs_get", "net_try")
        with mock.patch.multiple(jobtrace, _ef=ef, **{n: boom for n in names}):
            n0 = (len(jobtrace._windows), len(jobtrace._waiting), len(jobtrace._own_files))
            total_off, n_off, b_off = scenario()
            self.assertEqual(gradesep._neighbours(neighbours_md(0.0), gradesep.mapcells.CellKey(14, 5, 6),
                                                  [gradesep.mapcells.CellKey(14, 5, 7)]), ["R"])
            with mock.patch.object(budget, "_shedders", [lambda: None]), \
                    mock.patch.object(budget, "trim", lambda: None), \
                    mock.patch.object(budget, "memory_mb", lambda *a, **k: 100.0):
                budget._shed(100.0, "test", collect=False)
            with mock.patch.object(stackdump, "log") as lg:
                stackdump.dump("off")
            self.assertNotIn("(jobtrace", lg.warning.call_args[0][3], "faulthandler's text alone")
            self.assertEqual((len(jobtrace._windows), len(jobtrace._waiting), len(jobtrace._own_files)), n0)
        self.assertEqual(called, [])
        self.assertEqual(ef.lines, [], "no record")
        self.assertIsNone(getattr(b_off, "jt", None), "no sites slot set")
        fn, own = revisit.task(lambda: 1)
        self.assertIsNone(getattr(own, "kind", None))
        # (the same work with the trace on: the same counts)
        ef_on = FakeEf()
        with mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", ef_on):
            total_on, n_on, b_on = scenario()
        self.assertEqual((total_on, n_on), (total_off, n_off))
        self.assertEqual(sum(b_on.jt.values()), b_on.n + b_on.lidar, "every fault of the build has its site")

    def test_wfs_off_records_nothing(self):
        """roadz's WFS pages with the trace off: wfs_get and net_try never called, no record, no attempt state; the
        same requests (a 503 then the answer) and the same lines as with it on."""
        called = []

        def boom(*a, **k):
            called.append(a)
            raise AssertionError("called with the trace off")
        self.assertFalse(jobtrace.ON)
        ef = FakeEf()
        with mock.patch.multiple(jobtrace, _ef=ef, wfs_get=boom, net_try=boom):
            rz, tr = wfs(BUSY, EMPTY)
            got = rz._ign(FR)
        self.assertEqual((called, ef.lines, len(got), len(tr.calls)), ([], [], 0, 2))
        self.assertIsNone(getattr(jobtrace._wfs, "st", None))
        with mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", FakeEf()):
            rz2, tr2 = wfs(BUSY, EMPTY)
            self.assertEqual((len(rz2._ign(FR)), len(tr2.calls)), (0, 2))
        self.assertEqual([c[0] for c in tr.calls], [c[0] for c in tr2.calls], "the same requests")


class FaultSiteTest(Traced):
    def test_plan_record_names_its_fault_sites(self):
        """ONE fault-site test: faults said at two lines (one in a pool task of the build) are the plan record's
        sites, the most first, each its caller's file:line; the build's counts as without the trace."""
        tok = jobtrace.plan_begin(KEY)
        b = revisit.begin()
        here = Path(__file__).name
        with ThreadPoolExecutor(1) as ex:
            fn, own = revisit.task(lambda: revisit.fault())
            line_task = sys._getframe().f_lineno - 1
            revisit.bind(ex.submit(fn), own).result()
        for _ in range(2):
            revisit.fault(here=True)
            line_two = sys._getframe().f_lineno - 1
        revisit.end(b)
        jobtrace.plan_end(tok, KEY, True, b, [])
        self.assertEqual(b.n, 4, "the task's fault in its scope and again with its result taken, as off")
        rec = self.ef.of("plan")[0]
        self.assertEqual(sorted(rec["sites"]), sorted([[f"{here}:{line_two}", 2], [f"{here}:{line_task}", 2]]),
                         "the task's fault twice, as its count")
        self.assertNotIn("sites_rest", rec)
        self.assertFalse(rec["whole"])

    def test_every_fault_of_a_plan_has_a_site(self):
        """Faults reaching a build by carry, a taken record (no sites: its taker's line), an expiry outside a scope
        and a pool task with no scope of the build's: its sites sum to n + lidar, each named; past SITES_TOP the plan
        record sums the rest."""
        here = Path(__file__).name
        tok = jobtrace.plan_begin(KEY)
        b = revisit.begin()
        revisit.carry(3, 2)
        line_carry = sys._getframe().f_lineno - 1
        revisit.taken((2, 1, None))
        line_taken = sys._getframe().f_lineno - 1
        out = {}
        t = threading.Thread(target=lambda: out.update(fo=revisit.task(lambda: revisit.fault(lidar=True))))
        t.start()
        t.join()
        fn, own = out["fo"]
        line_task = sys._getframe().f_lineno - 4
        with ThreadPoolExecutor(1) as ex:
            revisit.bind(ex.submit(fn), own).result()
            line_res = sys._getframe().f_lineno - 1
        with mock.patch.object(jobtrace, "SITES_TOP", 2):
            for i in range(3):
                exec(compile("\n" * i + "revisit.fault(here=True)", "g.py", "exec"), {"revisit": revisit})
            revisit.end(b)
            jobtrace.plan_end(tok, KEY, True, b, [])
        self.assertEqual((b.n, b.lidar), (3 + 2 + 3, 2 + 1 + 1))
        self.assertEqual(sum(b.jt.values()), b.n + b.lidar)
        self.assertEqual(b.jt, {f"{here}:{line_carry}": 5, f"{here}:{line_taken}": 3, f"{here}:{line_task}": 1,
                                "g.py:1": 1, "g.py:2": 1, "g.py:3": 1})
        self.assertNotIn(f"{here}:{line_res}", b.jt, "the task's own site, not its taker's")
        rec = self.ef.of("plan")[0]
        self.assertEqual(rec["sites"], [[f"{here}:{line_carry}", 5], [f"{here}:{line_taken}", 3]])
        self.assertEqual(rec["sites_rest"], 4)

    def test_sites_capped(self):
        b = revisit.begin()
        try:
            with mock.patch.object(jobtrace, "SITES_MAX", 2):
                for i in range(4):
                    exec(compile("\n" * i + "revisit.fault(here=True)", "f.py", "exec"), {"revisit": revisit})
        finally:
            revisit.end(b)
        self.assertEqual(b.jt, {"f.py:1": 1, "f.py:2": 1, "~other": 2})


class BoundWaitTest(Traced):
    def _later(self, fn, s):
        t = threading.Timer(s, fn)
        t.start()
        self.addCleanup(t.join)

    def test_pool_future_named_by_its_function(self):
        """A plan window's thread blocked on a bound future: an f_<fn> wait, the faults still taken."""
        ev = threading.Event()

        def cells_job():
            ev.wait(5)
            return 3
        tok = jobtrace.plan_begin(KEY)
        with ThreadPoolExecutor(1) as ex:
            fn, own = revisit.task(cells_job)
            self.assertEqual(own.kind, "f_cells_job")
            fut = revisit.bind(ex.submit(fn), own)
            self._later(ev.set, 0.1)
            self.assertEqual(fut.result(), 3)
            self.assertIsNone(fut.exception(), "a done future: no wait")
        jobtrace.plan_end(tok, KEY, True, mock.Mock(n=0, lidar=0), [])
        waits = [r for r in self.ef.of("wait") if r["kind"].startswith("f_")]
        self.assertEqual([r["kind"] for r in waits], ["f_cells_job"])
        self.assertEqual(waits[0]["cls"], "helper")
        self.assertIn("f_cells_job", self.ef.of("plan")[0]["waits"])
        self.assertEqual(jobtrace._waiting, {})

    def test_outer_named_wait_counted_once_and_lambda_named(self):
        """gradesep's neighbour cells: f_gradesep_cells (fut_result round the bound futures), never f_lambda too."""
        tok = jobtrace.plan_begin(KEY)
        got = gradesep._neighbours(neighbours_md(), gradesep.mapcells.CellKey(*KEY),
                                   [gradesep.mapcells.CellKey(14, 5, 7), gradesep.mapcells.CellKey(14, 6, 7)])
        jobtrace.plan_end(tok, KEY, True, mock.Mock(n=0, lidar=0), [])
        self.assertEqual(got, ["R", "R"])
        kinds = {r["kind"] for r in self.ef.of("wait")}
        self.assertEqual(kinds, {"f_gradesep_cells"})
        self.assertEqual(set(self.ef.of("plan")[0]["waits"]), {"f_gradesep_cells"})
        self.assertEqual(jobtrace.fut_kind(lambda: 1), "f_lambda")

    def test_exception_and_timeout_unchanged(self):
        tok = jobtrace.plan_begin(KEY)
        with ThreadPoolExecutor(1) as ex:
            ev = threading.Event()

            def bad():
                ev.wait(5)
                raise KeyError("x")
            fn, own = revisit.task(bad)
            fut = revisit.bind(ex.submit(fn), own)
            from concurrent.futures import TimeoutError as FTimeout
            with self.assertRaises(FTimeout):
                fut.result(0.01)
            ev.set()
            with self.assertRaises(KeyError):
                fut.result()
        jobtrace.plan_end(tok, KEY, True, mock.Mock(n=0, lidar=0), [])
        self.assertEqual(jobtrace._waiting, {})


class RecordShapeTest(Traced):
    def test_plan_read_by_source_with_the_job(self):
        """Short plans read: memo (this process's), stage (its short road stage), shared (another process's); the job
        this thread works for named."""
        def work(*a):
            g = planner(short={KEY})
            g.cells[KEY] = []
            g._cell_plans(KEY)
            g2 = planner(stage_short={KEY})
            g2.cells[KEY] = []
            g2._cell_plans(KEY)
            planner(shared=Shared())._cell_plans(KEY)
            return 1
        work.__name__ = "roads_geo"
        self.ef.jobtrace_key = lambda a: ",".join(str(v) for v in a)
        jobtrace.job(work, (2, 0, 0), {})
        reads = self.ef.of("plan_read")
        job = self.ef.of("job")[0]["key"]
        self.assertEqual(job, "2,0,0")
        self.assertEqual([(r["cell"], r["src"], r["job"]) for r in reads],
                         [("14_5_6", "memo", job), ("14_5_6", "stage", job), ("14_5_6", "shared", job)])
        self.assertEqual(set(reads[0]), {"ev", "cell", "src", "job"})
        jobtrace.plan_read(KEY, "memo")
        self.assertIsNone(self.ef.of("plan_read")[-1]["job"], "outside a job: none")

    def test_roadz_wfs_record(self):
        """A page asked twice (a 503, then the answer) in a plan window of a job: one "roadz_wfs" record, its two
        attempts' seconds and statuses, the timeout used, ok, the cell's last page (ok); a page whose every attempt
        failed: failed, its error's name, the cell fallen back; outside a job and a plan: neither named."""
        def work(*a):
            tok = jobtrace.plan_begin(KEY)
            rz, tr = wfs(BUSY, EMPTY)
            self.assertEqual(len(rz._ign(FR)), 0)
            jobtrace.plan_end(tok, KEY, True, mock.Mock(n=0, lidar=0), [])
            return 1
        work.__name__ = "roads_geo"
        self.ef.jobtrace_key = lambda a: ",".join(str(v) for v in a)
        jobtrace.job(work, (2, 0, 0), {})
        r = self.ef.of("roadz_wfs")[0]
        self.assertEqual(set(r), {"ev", "cell", "page", "attempts", "retries", "errors", "tries", "s", "timeout",
                                  "status", "err", "feats", "cell_status", "pf", "job", "plan"})
        self.assertEqual({k: r[k] for k in ("cell", "page", "attempts", "retries", "errors", "status", "err", "feats",
                                            "cell_status", "pf", "job", "plan")},
                         {"cell": "14_8250_5630", "page": 0, "attempts": 2, "retries": 1, "errors": 1, "status": "ok",
                          "err": None, "feats": 0, "cell_status": "ok", "pf": False, "job": "2,0,0",
                          "plan": "14_5_6"})
        self.assertEqual([t[1] for t in r["tries"]], [503, 200])
        pol = netfetch.POLICIES["data.geopf.fr#ign_wfs"]
        self.assertEqual(r["timeout"], pol.timeout if pol.connect_timeout is None else
                         [pol.connect_timeout, pol.timeout])
        self.assertGreaterEqual(r["s"], sum(t[0] for t in r["tries"]))
        self.assertIsNone(getattr(jobtrace._wfs, "st", None), "closed")
        rz, tr = wfs(OSError("reset"))
        with self.assertRaises(netfetch.FetchError):
            rz._ign(FR)
        f = self.ef.of("roadz_wfs")[-1]
        n = len(tr.calls)
        self.assertEqual((f["attempts"], f["retries"], f["errors"], f["status"], f["cell_status"], f["job"],
                          f["plan"]), (n, n - 1, n, "failed", "fallback", None, None))
        self.assertEqual(f["err"], "FetchFailed")
        self.assertEqual([t[1] for t in f["tries"]], ["OSError"] * n)
        self.ef.lines.clear()
        netfetch.Fetcher(sleep=lambda s: None, transport=Transport(EMPTY)).get("https://data.geopf.fr/x")
        self.assertEqual(self.ef.of("roadz_wfs"), [], "another request: no record")

    def test_standin_shape(self):
        jobtrace.standin(gradesep.mapcells.CellKey(14, 5, 6), "roads", "osm_tags")
        self.assertEqual(self.ef.of("standin"), [{"ev": "standin", "cell": "14_5_6", "layer": "roads",
                                                   "why": "osm_tags"}])

    def test_shed_names_the_open_plan_cells_before_the_caches_go(self):
        seen = []
        tok = jobtrace.plan_begin(KEY)
        with mock.patch.object(budget, "_shedders", [lambda: seen.append(list(self.ef.of("shed")))]), \
                mock.patch.object(budget, "trim", lambda: None), \
                mock.patch.object(budget, "memory_mb", lambda *a, **k: 900.0):
            budget._shed(1234.56, "over 1200", collect=False)
        jobtrace.plan_end(tok, KEY, True, mock.Mock(n=0, lidar=0), [])
        rec = {"ev": "shed", "what": "over 1200", "mb": 1234.6, "during_plan": ["14_5_6"]}
        self.assertEqual(self.ef.of("shed"), [rec])
        self.assertEqual(seen, [[rec]], "recorded before the shedders ran")
        jobtrace.shed("idle 30 s")
        self.assertEqual(self.ef.of("shed")[-1]["during_plan"], [])


class StacksTest(Traced):
    def test_plan_threads_first_and_the_cap_passed(self):
        stop = threading.Event()
        opened = threading.Event()

        def plan():
            tok = jobtrace.plan_begin(KEY)
            opened.set()
            stop.wait(5)
            jobtrace.plan_end(tok, KEY, True, mock.Mock(n=0, lidar=0), [])
        t = threading.Thread(target=plan, name="plans_9")
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(stop.set)
        opened.wait(5)
        me = threading.get_ident()
        capped = f"Thread 0x{me:016x} [x] (most recent call first):\n  File \"a.py\", line 1 in f\n...\n"
        out = jobtrace.stacks_more(capped)
        head, _, rest = out.partition(capped)
        self.assertIn(f"Plan thread 0x{t.ident:016x} [plans_9] cells 14_5_6", head)
        self.assertIn("threads past faulthandler's cap", rest)
        self.assertIn(f"0x{t.ident:016x} [plans_9]", rest, "a thread faulthandler left out")
        self.assertNotIn(f"Thread 0x{me:016x} [", rest, "one it listed: not again")
        whole = f"Thread 0x{me:016x} [x] (most recent call first):\n"
        self.assertTrue(jobtrace.stacks_more(whole).endswith(whole), "under the cap: nothing after")
        with mock.patch.object(stackdump, "log") as lg:
            stackdump.dump("slow")
        self.assertIn("plan window threads first (jobtrace)", lg.warning.call_args[0][3])
        stop.set()


if __name__ == "__main__":
    unittest.main()
