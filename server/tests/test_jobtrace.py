"""tq384 stage 0's opt-in job trace (server/jobtrace.py, earthfast jobtrace.rs): off by default with nothing started,
one new file per process when on, nothing private in the records, the size caps, and digests that do not depend on
dict or set order. The traced runs are subprocesses (the flag is read once, at import)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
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
def work(a, b):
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
