"""tq384 stage 0's opt-in job trace (server/jobtrace.py, earthfast jobtrace.rs): off by default with nothing started,
one new file per process when on, nothing private in the records, the size caps, and digests that do not depend on
dict or set order. The traced runs are subprocesses (the flag is read once, at import)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import fast  # noqa: E402
import jobtrace  # noqa: E402

NATIVE = fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= jobtrace.NATIVE \
    and getattr(fast._ef, "JOBTRACE_ABI", None) == jobtrace.ABI


def _run(code, env_extra, cwd=None, timeout=60):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_JOBTRACE")}
    env.update(env_extra)
    env["PYTHONPATH"] = str(HERE) + os.pathsep + env.get("PYTHONPATH", "")
    r = subprocess.run([sys.executable, "-c", code], env=env, cwd=cwd or str(HERE), capture_output=True, text=True,
                       timeout=timeout)
    if r.returncode != 0:
        raise AssertionError(f"traced subprocess failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout


def _lines(d):
    files = sorted(Path(d).glob("jt-*.jsonl"))
    out = []
    for f in files:
        for ln in f.read_text(encoding="utf-8").splitlines():
            out.append(json.loads(ln))
    return files, out


class PureTest(unittest.TestCase):
    """The glue's own text rules (no native module needed)."""

    def test_strip_server_env(self):
        s = jobtrace.strip_server_env
        self.assertIsNone(s("BNGE_JOBTRACE=/x"))
        self.assertIsNone(s(" BNGE_JOBTRACE=/x  BNGE_JOBTRACE_RUN=1-2 "))
        self.assertEqual(s("A=1 BNGE_JOBTRACE=/x B=2"), "A=1 B=2")
        self.assertEqual(s("A=1  B=2 BNGE_JOBTRACE=/x"), "A=1 B=2")
        self.assertEqual(s("A=1  BNGE_JOBTRACE=/x B=2"), "A=1 B=2", "Codex r384 r2 P1: whitespace runs do not key")
        self.assertEqual(s("BNGE_JOBTRACE=/x A=1"), "A=1")
        self.assertEqual(s("BNGE_JOBTRACE=/x BNGE_JOBTRACE_RUN=1 A=1\tB=2"), "A=1 B=2")
        self.assertEqual(s("A=1  B=2"), "A=1 B=2", "the items joined by one space, trace or not")
        self.assertIsNone(s(""), "empty keys as unset")
        self.assertIsNone(s("   "))
        self.assertIsNone(s(None))

    def test_lock_kind_deep_folders(self):
        """Codex r384 P2: plancache's live locks (plans/<run>/r10/<sig>/) and seacarve's are named by their folder."""
        k = jobtrace._lock_kind
        self.assertEqual(k("/c/plans/helper/r10/0a1b2c3d.vTAG/14_1_2.npz.lock"), "w_plans")
        self.assertEqual(k("/c/plans/12-34/r10/0a1b2c3d/14_1_2.npz.lock"), "w_plans")
        self.assertEqual(k("/c/seacarve/v21/2026-11-01/lakes-0a1b2c/12/34.npz.lock"), "w_seacarve")

    def test_lock_dir_id(self):
        d = jobtrace.lock_dir_id
        a, b = d("/c/plans/r1/r10/sigA/14_1_2.npz.lock"), d("/c/plans/r1/r10/sigB/14_1_2.npz.lock")
        self.assertRegex(a, r"^[0-9a-f]{12}$")
        self.assertNotEqual(a, b, "the same lock name in two folders: two ids")
        self.assertEqual(a, d("/c/plans/r1/r10/sigA/14_1_3.npz.lock"), "one folder: one id")
        saved = jobtrace._salt
        try:
            jobtrace._salt = b"0123456789abcdef"
            self.assertNotEqual(d("/c/plans/r1/r10/sigA/14_1_2.npz.lock"), a, "keyed by the run's salt")
        finally:
            jobtrace._salt = saved

    def test_profiler_wrapped_job_unwrapped(self):
        """Codex r384 P2: a job the in-game runtime profiler wrapped (runtimeprofiler._run / _essential_run) is
        recorded with its own kind and key, never the profiler's session or job ids."""
        import runtimeprofiler

        def roads_geo(aid, gx, gy):
            return 1
        u = jobtrace.unwrap
        args = (14, 3, 4)
        full = ("chan", "sess" * 8, "f" * 32, roads_geo, args, {}, "r" * 32, {"mode": "full"})
        ess = ("chan", "sess" * 8, {"mode": "essential"}, roads_geo, args, {})
        self.assertEqual(u(runtimeprofiler._run, full), (roads_geo, args))
        self.assertEqual(u(runtimeprofiler._essential_run, ess), (roads_geo, args))
        self.assertEqual(u(roads_geo, args), (roads_geo, args))
        got = []
        saved = jobtrace.end
        try:
            jobtrace.end = lambda tok, ev, **f: got.append(f)
            jobtrace.job(lambda *a: None, full, {})
        finally:
            jobtrace.end = saved
        self.assertEqual(got[0]["kind"], "<lambda>", "a callable not the profiler's: as it is")

    def test_kind_of_never_raises(self):
        class Bad:
            @property
            def __name__(self):
                raise RuntimeError("no")
        self.assertEqual(jobtrace.kind_of(Bad()), "job")

    def test_lock_kind(self):
        k = jobtrace._lock_kind
        self.assertEqual(k("/c/plans/123-456/ab12cd9f/1_2_3.npz.lock"), "w_plans")
        self.assertEqual(k("C:\\cache\\dem\\v3\\12_3_4.tif.lock"), "w_dem")
        self.assertEqual(k("x.lock"), "w_lock")
        home = os.path.expanduser("~").replace("\\", "/").rstrip("/")
        if home and all(c.isascii() and (c.isalpha() or c in "_-") for c in home.split("/")[-1]):
            self.assertEqual(k(home + "/1_2.lock"), "w_lock", "the home folder's names are never a kind")

    def test_cell_name(self):
        self.assertEqual(jobtrace.cell_name((14, 4823, 6160)), "14_4823_6160")

    def test_off_hooks_are_one_test(self):
        """This test process has no BNGE_JOBTRACE: ON is False (each hook is `if jobtrace.ON`)."""
        if os.environ.get("BNGE_JOBTRACE"):
            self.skipTest("the test run itself is traced")
        self.assertFalse(jobtrace.ON)


class LidarNotesTest(unittest.TestCase):
    """(slice 2) the lidar cell record's reasons and outcome, with emit captured (no native module needed)."""

    def setUp(self):
        self.got = []
        self._emit = jobtrace.emit
        jobtrace.emit = lambda ev, **f: self.got.append(dict(f, ev=ev))
        jobtrace._lz.d = None
        jobtrace._lz.sink = None
        jobtrace._lz_bad.clear()

    def tearDown(self):
        jobtrace.emit = self._emit
        jobtrace._lz.d = None
        jobtrace._lz.sink = None
        jobtrace._lz_bad.clear()

    def test_cell_thread_records_go_to_the_sink(self):
        """Codex r384 P1 #2 (round 2): a gap_answers cell thread (lz_run) writes nothing itself while the sink is open:
        its record is appended and written by the parent's close(); a thread running after close() writes its own once
        its fn has returned (round 4: test_late_cell_writes_only_after_its_work)."""
        import threading
        main = threading.get_ident()
        on = []
        real = jobtrace.emit
        jobtrace.emit = lambda ev, **f: (on.append(threading.get_ident()), real(ev, **f))
        sink = jobtrace.LzSink()

        def cell(k):
            jobtrace.lz_begin(k)
            jobtrace.lz_end("lidar", k, "raw")
        t = threading.Thread(target=jobtrace.lz_run, args=(sink, cell, (14, 1, 2)))
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.got, [], "held in the sink while it is open")
        sink.close()
        self.assertEqual([r["outcome"] for r in self.got], ["raw"])
        self.assertEqual(on, [main], "written on the parent")
        t = threading.Thread(target=jobtrace.lz_run, args=(sink, cell, (14, 1, 3)))
        t.start()
        t.join(5)
        self.assertEqual(len(self.got), 2, "a late thread (sink closed) writes its own")
        sink.close()
        self.assertEqual(len(self.got), 2, "written once")

    def test_no_held_state_on_the_parent(self):
        """Codex r384 P2 (round 2): an inline read on the parent thread (gap_answers' prefetched build) leaves no
        state behind: this thread's next record is written at once."""
        k = (14, 1, 2)
        jobtrace.lz_begin(k)
        jobtrace.lz_end("lidar", k, "raw")
        self.assertEqual(len(self.got), 1)
        self.assertIsNone(getattr(jobtrace._lz, "sink", None))
        self.assertFalse(hasattr(jobtrace, "lz_defer"))

    def test_gap_answers_threads_do_no_trace_work(self):
        """roadz gap_answers' build / from_cdn: no trace call in them (no work after the answer is published); the
        threads start through lz_run with the sink, closed after the decisions."""
        import roadz
        with open(roadz.__file__, encoding="utf-8") as f:
            src = f.read()
        body = src[src.index("def build(key):"):src.index("sink = jobtrace.LzSink()")]
        self.assertNotIn("jobtrace", body)
        self.assertIn("target=jobtrace.lz_run, args=(sink, fn, key)", src)
        join = src[src.index("tje = time.monotonic()"):]
        self.assertLess(join.index("self._decide("), join.index("sink.close()"), "the sink closed after the decisions")
        self.assertLess(join.index("self._decide("), join.index('jobtrace.wait("lidar_join"'),
                        "the join's record made after the decisions")

    def test_outcome_from_notes(self):
        k = (14, 1, 2)
        jobtrace.lz_begin(k)
        jobtrace.lz_note(cdn="block_absent")
        jobtrace.lz_note(src="raw")
        jobtrace.lz_end("lidar", k, None, None, False)
        jobtrace.lz_begin(k)
        jobtrace.lz_note(kept="kept")
        jobtrace.lz_end("lidar", k)
        jobtrace.lz_begin(k)
        jobtrace.lz_note(cip=True)
        jobtrace.lz_end("lidar", k)
        jobtrace.lz_begin(k)
        jobtrace.lz_end("lidar", k, "no_product", None, True)
        self.assertEqual([(r["outcome"], r["cdn"], r["cip"], r["cdn_only"]) for r in self.got],
                         [("raw", "block_absent", False, False), ("kept", None, False, False),
                          ("cip", None, True, False), ("no_product", None, False, True)])
        self.assertTrue(all(r["ev"] == "lidar" and r["cell"] == "14_1_2" for r in self.got))

    def test_no_record_without_its_frame(self):
        jobtrace.lz_note(cdn="accepted")        # (no frame: nothing)
        jobtrace.lz_end("lidar", (14, 1, 2))
        jobtrace.lz_begin((14, 1, 2))
        jobtrace.lz_end("ign", (14, 1, 2))      # (another source: no record, the frame closed)
        jobtrace.lz_begin((14, 1, 2))
        jobtrace.lz_end("lidar", (14, 1, 3))    # (another cell: a frame left by an escaped exception)
        self.assertEqual(self.got, [])
        self.assertIsNone(jobtrace._lz.d)

    def test_faults(self):
        f = jobtrace.lz_fault
        self.assertEqual(f(FileNotFoundError(2, "No such file", "/c/roadz/lidar/14/1/2.npz.gaps.json")), "gaps_absent")
        self.assertEqual(f(FileNotFoundError(2, "No such file", "/c/roadz/lidar/14/1/2.npz")), "FileNotFoundError")
        jobtrace.lz_begin((14, 1, 2))
        jobtrace.lz_note(kept="refused_lkey")
        self.assertEqual(f(ValueError("a CDN cell no longer this server's measurement")), "kept_refused")
        jobtrace._lz.d = None
        self.assertEqual(f(ValueError("x")), "ValueError")

    def test_block_refusals_named_for_their_cells(self):
        class FetchError(Exception):
            pass
        jobtrace.lz_block("lidarz", "vk", 1, 2, ValueError("not the file its name holds"))
        jobtrace.lz_block("lidarz", "vk", 1, 3, ValueError("9999999 bytes"))
        jobtrace.lz_block("lidarz", "vk", 1, 4, ValueError("bad signature"))
        jobtrace.lz_block("lidarz", "vk", 1, 5, FetchError("404"))
        self.assertEqual([r["outcome"] for r in self.got],
                         ["refused_hash", "refused_size", "refused_signature", "unavailable"])
        why = jobtrace.lz_block_why
        self.assertEqual([why("lidarz", "vk", 1, y) for y in (2, 3, 4, 5, 6)],
                         ["block_refused_hash", "block_refused_size", "block_refused_signature", "block_unavailable",
                          "block_absent"])
        jobtrace.lz_block("lidarz", "vk", 1, 4, None, 100, 0.5)    # (fetched later: no refusal kept)
        self.assertEqual(why("lidarz", "vk", 1, 4), "block_absent")
        self.assertEqual((self.got[-1]["outcome"], self.got[-1]["bytes"]), ("fetched", 100))

    def test_late_cells(self):
        import threading
        ev = threading.Event()
        alive = threading.Thread(target=lambda key: ev.wait(10), args=((14, 1, 2),), daemon=True)
        done = threading.Thread(target=lambda key: None, args=((14, 1, 3),), daemon=True)
        alive.start()
        done.start()
        done.join()
        try:
            self.assertEqual(jobtrace.late_cells([alive, done]), (1, ["14_1_2"]))
        finally:
            ev.set()
            alive.join()

    def test_late_cells_of_sink_threads(self):
        """Codex r384 r3 P2: a gap_answers thread started through lz_run (args sink, fn, key) is named by its cell,
        not by the sink."""
        import threading
        ev = threading.Event()
        sink = jobtrace.LzSink()
        t = threading.Thread(target=jobtrace.lz_run, args=(sink, lambda key: ev.wait(10), (14, 7, 9)), daemon=True)
        t.start()
        try:
            self.assertEqual(jobtrace.late_cells([t]), (1, ["14_7_9"]))
        finally:
            ev.set()
            t.join()

    def test_cell_thread_never_waits_on_the_trace(self):
        """Codex r384 r3 P1: with the writer held (emit blocked) a cell thread's records (lidar, net, wait, lzblock)
        all go to the sink with no lock, so the thread finishes at once; the parent's close() writes them once."""
        import threading
        gate = threading.Event()
        real = jobtrace.emit
        jobtrace.emit = lambda ev, **f: (gate.wait(30), self.got.append(dict(f, ev=ev)))
        calls = []

        class EF:
            def jobtrace_host(self, url):
                return "h.example"

            def jobtrace_wait(self, kind, secs):
                calls.append(kind)

            def jobtrace_emit(self, ev, f):
                raise AssertionError("a cell thread wrote a record itself")
        ef, jobtrace._ef = jobtrace._ef, EF()
        try:
            sink = jobtrace.LzSink()

            def cell(k):
                jobtrace.lz_begin(k)
                jobtrace.net(lambda url, kind: type("R", (), {"status": 200, "body": b"xx"})(), "https://h/x", "lidar")
                jobtrace.wait("w_lidar", 0.1, lock="a.lock")
                jobtrace.lz_block("lidarz", "vk", 1, 2, None, 10, 0.1)
                jobtrace.lz_end("lidar", k, "raw")
            t = threading.Thread(target=jobtrace.lz_run, args=(sink, cell, (14, 1, 2)), daemon=True)
            t.start()
            t.join(5)
            self.assertFalse(t.is_alive(), "the cell thread waited on the trace")
            self.assertEqual(self.got, [])
            gate.set()
            sink.close()
            self.assertEqual(sorted(r["ev"] for r in self.got), ["lidar", "lzblock", "net", "wait"])
            self.assertEqual(calls, ["net_h_example", "w_lidar"], "frame waits noted on the thread itself")
        finally:
            gate.set()
            jobtrace._ef = ef
            jobtrace.emit = real

    def test_sink_writes_each_record_once_under_a_racing_close(self):
        import threading
        sink = jobtrace.LzSink()
        go = threading.Barrier(9)

        def put(i):
            go.wait()
            for n in range(500):
                sink.put("lidar", {"cell": f"{i}_{n}"})
        ts = [threading.Thread(target=put, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        go.wait()
        sink.close()
        for t in ts:
            t.join(10)
        sink.close()
        cells = [r["cell"] for r in self.got]
        self.assertEqual(len(cells), 4000)
        self.assertEqual(len(set(cells)), 4000)

    def test_late_cell_writes_only_after_its_work(self):
        """Codex r384 r4 P1: a cell thread still running when the parent close()s the sink calls the writer only once
        its fn has returned: with the writer held (emit blocked), its records made after the close (net, lzblock,
        wait, lidar) are appended, and its answer and its shared claim's release (what another cell waits on) come
        through; then it writes each of its records once itself, the ones held before the close by the parent."""
        import threading
        import time
        gate = threading.Event()
        real = jobtrace.emit
        jobtrace.emit = lambda ev, **f: (gate.wait(30), self.got.append(dict(f, ev=ev)))

        class EF:
            def jobtrace_host(self, url):
                return "h.example"

            def jobtrace_wait(self, kind, secs):
                pass

            def jobtrace_emit(self, ev, f):
                raise AssertionError("a cell thread wrote a record itself")
        ef, jobtrace._ef = jobtrace._ef, EF()
        closed, answer, released, returned = threading.Event(), {}, threading.Event(), threading.Event()
        sink = jobtrace.LzSink()

        def cell(k):
            jobtrace.lz_begin(k)
            jobtrace.wait("w_lidarz", 0.1, lock="b.lock")       # (held before the close: the parent writes it)
            closed.wait(10)
            jobtrace.net(lambda url, kind: type("R", (), {"status": 200, "body": b"xx"})(), "https://h/x", "lidar")
            jobtrace.lz_block("lidarz", "vk", 1, 2, None, 10, 0.1)
            released.set()                  # (decisions.Store._download's ev.set(): another cell's wait ends)
            jobtrace.lz_end("lidar", k, "cdn")
            answer[str(k)] = [1]            # (gap_answers' done[key])
            returned.set()
        try:
            t = threading.Thread(target=jobtrace.lz_run, args=(sink, cell, (14, 1, 2)), daemon=True)
            t.start()
            closer = threading.Thread(target=sink.close, daemon=True)   # (the parent: its drain held by the gate)
            closer.start()
            for _ in range(200):
                if not sink._open:
                    break
                time.sleep(0.01)
            self.assertFalse(sink._open)
            closed.set()
            self.assertTrue(released.wait(5), "the claim's release waited on the trace")
            self.assertTrue(returned.wait(5), "the answer waited on the trace")
            self.assertEqual(answer, {str((14, 1, 2)): [1]})
            self.assertEqual(self.got, [], "nothing written while the writer is held")
            gate.set()
            t.join(5)
            closer.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(sorted(r["ev"] for r in self.got), ["lidar", "lzblock", "net", "wait"], "each once")
            self.assertEqual(len(sink._held), 0)
        finally:
            gate.set()
            jobtrace._ef = ef
            jobtrace.emit = real

    def test_sink_threads_racing_close_write_each_record_once(self):
        """Round 4: lz_run threads ending while the parent close()s: every record written exactly once, with no
        second close() (a thread's own ended() writes what close() left)."""
        import threading
        sink = jobtrace.LzSink()
        go = threading.Barrier(9)

        def cell(i):
            go.wait()
            for n in range(500):
                sink.put("lidar", {"cell": f"{i}_{n}"})
        ts = [threading.Thread(target=jobtrace.lz_run, args=(sink, cell, i)) for i in range(8)]
        for t in ts:
            t.start()
        go.wait()
        sink.close()
        for t in ts:
            t.join(10)
        cells = [r["cell"] for r in self.got]
        self.assertEqual(len(cells), 4000)
        self.assertEqual(len(set(cells)), 4000)

    def test_sink_bounded(self):
        sink = jobtrace.LzSink()
        for n in range(sink.HELD_MAX + 5):
            sink.put("lidar", {"cell": str(n)})
        self.assertEqual(sink.lost, 5)
        sink.close()
        self.assertEqual(len(self.got), sink.HELD_MAX)

    def test_kept_ok_reasons(self):
        """lidarz.kept_ok's answer as before (False), its reason noted in the cell's frame."""
        import lidarz
        saved = (lidarz.enabled, lidarz.lkey)

        class L:
            lidarz = ("old", "ik", b"")

        class RZ:
            def lidar_inputs(self, key):
                return [], [], []
        try:
            for en, lk, want in ((False, "new", "off"), (True, "new", "refused_lkey"), (True, "old", "no_inputs")):
                lidarz.enabled = (lambda v: (lambda: v))(en)
                lidarz.lkey = (lambda v: (lambda: (v, b"")))(lk)
                jobtrace.lz_begin((14, 1, 2))
                with unittest.mock.patch.object(jobtrace, "ON", True):
                    self.assertIs(lidarz.kept_ok(RZ(), (14, 1, 2), L()), False)
                self.assertEqual(jobtrace._lz.d.get("kept"), want)
                jobtrace._lz.d = None
        finally:
            lidarz.enabled, lidarz.lkey = saved


class CensusTest(unittest.TestCase):
    def test_census_off_starts_nothing(self):
        if jobtrace.ON:
            self.skipTest("the test run itself is traced")
        import threading
        n = threading.active_count()
        self.assertIsNone(jobtrace.census_start(object()))
        self.assertEqual(threading.active_count(), n)

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc/self/status")
    def test_status(self):
        st = jobtrace._status_mb()
        self.assertGreater(st.get("rss_mb", 0), 0)
        self.assertIn("anon_mb", st)
        self.assertGreater(st.get("threads", 0), 0)


@unittest.skipUnless(NATIVE, f"earthfast {jobtrace.NATIVE} with JOBTRACE_ABI {jobtrace.ABI}")
class TracedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bnge-jt-")
        self.dir = os.path.join(self.tmp.name, "trace")

    def tearDown(self):
        self.tmp.cleanup()

    def test_off_starts_nothing(self):
        out = _run("import jobtrace, fast; print(jobtrace.ON, fast._ef.jobtrace_stats()[0])", {})
        self.assertEqual(out.split(), ["False", "False"])
        self.assertFalse(os.path.exists(self.dir))

    def test_relative_dir_refused(self):
        out = _run("import jobtrace; print(jobtrace.ON)", {"BNGE_JOBTRACE": "trace"}, cwd=self.tmp.name)
        self.assertEqual(out.split(), ["False"])
        self.assertEqual(os.listdir(self.tmp.name), [], "nothing made under the working directory")

    def test_records(self):
        code = r'''
import os, subprocess, sys, time
import jobtrace
assert jobtrace.ON
class R:
    status = 200
    body = b"x" * 10
jobtrace.net(lambda url, kind, *a: R(), "https://user:pw@Tiles.Example.org:8443/a/b.png?token=SECRET#f", "demand")
try:
    jobtrace.net(lambda url, kind, *a: 1 / 0, "http://other.example/q?key=SECRET", "predownload")
except ZeroDivisionError:
    pass
jobtrace.emit("probe", path="/home/someone/private/file.npz", url="https://e.example/x?sig=SECRET",
              long="z" * 500, Bad_Name=1)
import fast
fast._ef.jobtrace_emit("probe2", {"ev": "no", "pid": 1, "ok": 2})
tok = jobtrace.begin()
jobtrace.wait("lidar_join", 0.25, src="lidar")
jobtrace.once_wait(lambda lock, ready, wait_s, kind, *a: (None, True), "/c/plans/1-2/abc9/14_1_2.npz.lock",
                   None, 1.0, "demand", None, None, None, False)
jobtrace.end(tok, "plan", cell=jobtrace.cell_name((14, 1, 2)), mine=True)
def work(a, name, b):
    return a + b
assert jobtrace.job(work, (14, "tile.a"), {"b": 1}) == 15
subprocess.run([sys.executable, "-c", "import jobtrace; assert jobtrace.ON; jobtrace.emit('child'); jobtrace.flush(2000)"],
               check=True)
assert jobtrace.flush(2000)
print(os.environ["BNGE_JOBTRACE_RUN"])
'''
        run, _, salt = _run(code, {"BNGE_JOBTRACE": self.dir}).strip().partition(":")
        self.assertEqual(len(salt), 16, "the run's lock-folder salt, inherited by its workers in the variable")
        files, recs = _lines(self.dir)
        # The child's own flush waits only 2 s, so on a loaded machine its file can still be missing here: poll
        # (up to 30 s) instead of failing on a slow start; a file that never comes still fails below.
        deadline = time.monotonic() + 30.0
        while len(files) < 2 and time.monotonic() < deadline:
            time.sleep(0.25)
            files, recs = _lines(self.dir)
        self.assertEqual(len(files), 2, "one file per process")
        text = "".join(f.read_text(encoding="utf-8") for f in files)
        for bad in ("SECRET", "someone", "private", "token", "user:pw", "/a/b", salt):
            self.assertNotIn(bad, text)
        self.assertTrue(all(r["run"] == run for r in recs), "every line carries the run id, the child's too")
        self.assertTrue(all({"t", "pid", "tid", "seq", "ev"} <= set(r) for r in recs))
        opens = [r for r in recs if r["ev"] == "open"]
        self.assertEqual(sorted(r["root"] for r in opens), [False, True])
        by = {}
        for r in recs:
            by.setdefault(r["ev"], []).append(r)
        nets = by["net"]
        self.assertEqual([n["host"] for n in nets], ["tiles.example.org:8443", "other.example"])
        self.assertEqual([n["ok"] for n in nets], [True, False])
        self.assertEqual(nets[0]["bytes"], 10)
        self.assertEqual(nets[1]["status"], "ZeroDivisionError")
        p = by["probe"][0]
        self.assertEqual(p["path"], "file.npz")
        self.assertEqual(p["url"], "e.example")
        self.assertLessEqual(len(p["long"]), 96)
        self.assertNotIn("Bad_Name", p)
        p2 = by["probe2"][0]
        self.assertEqual((p2["ev"], p2["ok"]), ("probe2", 2), "a field never overrides the header")
        self.assertNotEqual(p2["pid"], 1)
        w = [r for r in by["wait"] if r["kind"] == "w_plans"][0]
        self.assertEqual((w["lock"], w["outcome"], w["cls"], w["rank"]), ("14_1_2.npz.lock", "mine", "plan", "demand"))
        self.assertRegex(w["ld"], r"^[0-9a-f]{12}$", "the lock's folder as a salted id, no path")
        plan = by["plan"][0]
        self.assertEqual(plan["cell"], "14_1_2")
        self.assertEqual(plan["waits"]["lidar_join"], [0.25, 1])
        self.assertIn("w_plans", plan["waits"])
        job = by["job"][0]
        self.assertEqual((job["kind"], job["key"], job["outcome"]), ("work", "14,tile.a", "ok"))
        self.assertIn("child", by)

    def test_lidar_and_mem_records(self):
        """(slice 2) a lidar cell's record and the census's, written: no path, no user name, the plan store counted."""
        code = r'''
import jobtrace
assert jobtrace.ON
jobtrace.lz_begin((14, 1, 2))
jobtrace.lz_note(cdn="item_absent", src="raw")
jobtrace.lz_end("lidar", (14, 1, 2), None, None, True)
jobtrace.lz_block("lidarz", "vk", 3, 4, ValueError("bad signature"))
class P:
    cells = {1: 1, 2: 2}
    short = {1}
class S:
    pass
srv = S()
srv.plan_store = S()
srv.plan_store.planners = {"a": P(), "b": P()}
jobtrace.census(srv)
t = jobtrace.census_start(srv, every=60)
assert t is not None and t.daemon and t.name == "jobtrace-tick"
assert jobtrace.flush(2000)
'''
        _run(code, {"BNGE_JOBTRACE": self.dir})
        _files, recs = _lines(self.dir)
        by = {}
        for r in recs:
            by.setdefault(r["ev"], []).append(r)
        li = by["lidar"][0]
        self.assertEqual((li["cell"], li["outcome"], li["cdn"], li["cdn_only"]), ("14_1_2", "raw", "item_absent", True))
        self.assertEqual(by["lzblock"][0]["outcome"], "refused_signature")
        self.assertNotIn("vk", by["lzblock"][0].values(), "the version key is no field")
        m = by["mem"][0]
        self.assertEqual((m["plan_planners"], m["plan_cells"], m["plan_short"]), (2, 4, 2))
        self.assertGreater(m["py_blocks"], 0)
        if sys.platform.startswith("linux"):
            self.assertGreater(m["rss_mb"], 0)
        self.assertEqual(m["trace_dropped"], 0)
        home = os.path.basename(os.path.expanduser("~"))
        vals = []

        def walk(v):            # (the values only: a field's name such as "root" is no user's; Codex r384 P2)
            if isinstance(v, dict):
                for x in v.values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    walk(x)
            else:
                vals.append(str(v))
        walk(recs)
        self.assertNotIn(self.dir, json.dumps(recs))
        if len(home) > 3:
            self.assertFalse([v for v in vals if home in v], "the home folder's name in no value")

    def test_digest_stable(self):
        code = r'''
import jobtrace
import numpy as np
a = jobtrace.digest({"a": 1, "b": {3, 2, 1}, "c": [1.5, (2, "x")], "stages": {"t": 1.0}, "time": 9})
b = jobtrace.digest({"c": [1.5, (2, "x")], "b": {1, 2, 3}, "a": 1, "stages": {"t": 2.0}})
c = jobtrace.digest({"a": 1, "b": {3, 2, 1}, "c": [1.5000001, (2, "x")]})
d = jobtrace.digest(np.arange(6, dtype=np.int32).reshape(2, 3))
e = jobtrace.digest(np.arange(6, dtype=np.int64).reshape(2, 3))
f = jobtrace.digest(np.arange(6, dtype=np.int32).reshape(3, 2))
print(a[0], b[0], c[0], d[0], e[0], f[0])
'''
        a, b, c, d, e, f = _run(code, {"BNGE_JOBTRACE": self.dir}).split()
        self.assertEqual(a, b, "dict and set order, and the stages / time keys, change no digest")
        self.assertNotEqual(a, c)
        self.assertEqual(len({d, e, f}), 3, "an array's dtype and shape are in its digest")

    def test_file_cap(self):
        """Past its file's cap (1 MB here, the open call's own argument) one "cap" line and the trace off."""
        code = ("import fast\nef = fast._ef\nassert ef.jobtrace_open(%r, 'r1', None, 1, 1024)\n"
                "for i in range(12000):\n"
                "    ef.jobtrace_emit('fill', {'i': i, 's': 'y' * 90})\n"
                "    if i %% 2000 == 0:\n"
                "        ef.jobtrace_flush(2000)\n"
                "ef.jobtrace_flush(3000)\nprint(ef.jobtrace_stats()[0])" % self.dir)
        out = _run(code, {})
        self.assertEqual(out.split(), ["False"], "the trace is off in the process past its cap")
        files, recs = _lines(self.dir)
        self.assertEqual(len(files), 1)
        self.assertLessEqual(files[0].stat().st_size, (1 << 20) + 512)
        self.assertEqual(recs[-1]["ev"], "cap")

    def test_full_dir_writes_nothing(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "other.bin"), "wb") as f:
            f.write(b"\0" * (2 << 20))
        code = ("import fast, time\nok = fast._ef.jobtrace_open(%r, 'r1', None, 64, 1)\n"
                "fast._ef.jobtrace_emit('x')\nfast._ef.jobtrace_flush(1000)\nprint(fast._ef.jobtrace_stats()[0])"
                % self.dir)
        out = _run(code, {})
        self.assertEqual(out.split(), ["False"])
        self.assertEqual(sorted(os.listdir(self.dir)), ["other.bin"])

    @unittest.skipIf(os.name == "nt", "symbolic links")
    def test_symlinked_dir_refused(self):
        real = os.path.join(self.tmp.name, "real")
        os.makedirs(real)
        os.symlink(real, self.dir)
        out = _run("import jobtrace\njobtrace.emit('x')\njobtrace.flush(1000)\nimport fast\n"
                   "print(fast._ef.jobtrace_stats()[0])", {"BNGE_JOBTRACE": self.dir})
        self.assertEqual(out.split(), ["False"])
        self.assertEqual(os.listdir(real), [])


if __name__ == "__main__":
    unittest.main()
