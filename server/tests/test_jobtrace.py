"""tq384 stage 0's opt-in job trace (server/jobtrace.py, earthfast jobtrace.rs): off by default with nothing started,
one new file per process when on, nothing private in the records, the size caps, and digests that do not depend on
dict or set order. The traced runs are subprocesses (the flag is read once, at import)."""
import json
import os
import subprocess
import sys
import tempfile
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
        self.assertEqual(s("A=1  B=2 BNGE_JOBTRACE=/x"), "A=1  B=2", "Codex r384 P1 #1: other runs kept verbatim")
        self.assertEqual(s("BNGE_JOBTRACE=/x A=1"), "A=1")
        self.assertEqual(s("BNGE_JOBTRACE=/x BNGE_JOBTRACE_RUN=1 A=1\tB=2"), "A=1\tB=2")
        t = "A=1  B=2"
        self.assertIs(s(t), t)
        self.assertEqual(s("A=1  B=2"), "A=1  B=2", "text without the trace's items: itself, verbatim")
        self.assertEqual(s(""), "")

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
        jobtrace._lz.ready = None
        jobtrace._lz.defer = False
        jobtrace._lz_bad.clear()

    def tearDown(self):
        jobtrace.emit = self._emit
        jobtrace._lz.d = None
        jobtrace._lz.ready = None
        jobtrace._lz.defer = False
        jobtrace._lz_bad.clear()

    def test_deferred_record_written_after_the_publish(self):
        """Codex r384 P1 #2: a gap_answers cell thread's record is held at lz_end, written by its lz_flush (after the
        thread published its answer), and a held record is never lost: the next lz_begin on the thread writes it."""
        k = (14, 1, 2)
        jobtrace.lz_defer()
        jobtrace.lz_begin(k)
        jobtrace.lz_end("lidar", k, "raw")
        self.assertEqual(self.got, [], "held back until the answer is published")
        jobtrace.lz_flush()
        self.assertEqual([r["outcome"] for r in self.got], ["raw"])
        jobtrace.lz_flush()
        self.assertEqual(len(self.got), 1, "written once")
        jobtrace.lz_begin(k)
        jobtrace.lz_end("lidar", k, "cdn")
        jobtrace.lz_begin((14, 1, 3))           # (no flush between: the held one written first)
        self.assertEqual([r["outcome"] for r in self.got], ["raw", "cdn"])

    def test_gap_answers_threads_publish_before_their_record(self):
        """roadz gap_answers' build / from_cdn: held records (lz_defer), written after the cell's answer is in done."""
        import roadz
        with open(roadz.__file__, encoding="utf-8") as f:
            src = f.read()
        build = src[src.index("def build(key):"):src.index("def from_cdn(key):")]
        cdn = src[src.index("def from_cdn(key):"):src.index("threads, cdn = [], []")]
        for name, body in (("build", build), ("from_cdn", cdn)):
            self.assertLess(body.index("jobtrace.lz_defer()"), body.index("self.lines("), name)
            self.assertLess(body.rindex("done[str(key)]"), body.index("jobtrace.lz_flush()"), name)
            self.assertIn("finally:", body[body.rindex("done[str(key)]"):], name)
        join = src[src.index("tje = time.monotonic()"):]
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
        run = _run(code, {"BNGE_JOBTRACE": self.dir}).strip()
        files, recs = _lines(self.dir)
        self.assertEqual(len(files), 2, "one file per process")
        text = "".join(f.read_text(encoding="utf-8") for f in files)
        for bad in ("SECRET", "someone", "private", "token", "user:pw", "/a/b"):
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
assert t is not None and t.daemon and t.name == "jobtrace-mem"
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
        text = json.dumps(recs)
        self.assertNotIn(self.dir, text)
        if len(home) > 3:
            self.assertNotIn(home, text)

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
