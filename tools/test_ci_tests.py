"""tools/ci_tests.py: the shards, the verdict and the path filter. No test module is started but two made up here."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import ci_tests as ci  # noqa: E402


def report(module, **kw):
    return {"module": module, "ok": True, "ran": 3, "seconds": 1.0, "skipped": [], "xfailed": [], "stale": [], **kw}


class PlanTest(unittest.TestCase):
    def test_every_module_once_and_the_same_each_time(self):
        mods = [f"test_{i}" for i in range(50)]
        times = {m: (i * 7) % 23 for i, m in enumerate(mods[:40])}
        parts = ci.shards(mods, times, 4)
        self.assertEqual(sorted(m for p in parts for m in p), sorted(mods))
        self.assertEqual(parts, ci.shards(mods[::-1], dict(reversed(times.items())), 4))
        loads = [sum(times.get(m, ci.DEFAULT_S) for m in p) for p in parts]
        self.assertLessEqual(max(loads) - min(loads), 23)

    def test_a_new_file_is_planned_and_a_listed_one_is_not(self):
        listed = ci.entries("notrun linux test_b | reason\nnotrun any test_c.Case | reason\n")
        two = "class Case(unittest.TestCase): pass\nclass Other(unittest.TestCase): pass\n"
        self.assertEqual(ci.modules("linux", False, listed, ["test_a", "test_b", "test_c", "test_new"], lambda m: two),
                         ["test_a", "test_c", "test_new"])

    def test_a_module_whose_classes_are_all_listed_is_not_started(self):
        listed = ci.entries("notrun linux test_a.A | reason\nnotrun any test_a.B | reason\n")
        both = "class Helper: pass\nclass A(unittest.TestCase): pass\nclass B(A): pass\n"

        def planned(source, system="linux"):
            return ci.modules(system, True, listed, ["test_a"], lambda m: source)
        self.assertEqual(planned(both), [])
        self.assertEqual(planned(both, "windows"), ["test_a"], "A is not listed there")
        for more in ("class New(A): pass\n", "if x:\n    class New(A): pass\n", "from test_b import Case\n",
                     "from cases import *\n", "def load_tests(*a): pass\n"):
            self.assertEqual(planned(both + more), ["test_a"], more)
        self.assertEqual(planned("class A(unittest.TestCase): pass\n"), ["test_a"], "B is gone: started, a stale entry")
        self.assertEqual(planned(""), ["test_a"], "empty: started, so red")
        one = ci.entries("notrun any test_a.A.test_1 | reason\n")
        self.assertEqual(ci.modules("linux", True, one, ["test_a"], lambda m: both), ["test_a"], "one test of a class")

    def test_what_is_not_started_is_printed(self):
        said = []
        ci.print_not_run("linux", False, ci.entries(), said.append)
        self.assertIn("test_e2e", ci.not_started("linux", ci.entries()))
        self.assertTrue(any(line.startswith("NOT RUN on linux: test_e2e: not started") for line in said), said)

    def test_the_repo_s_own_plan(self):
        listed = ci.entries()
        for system in ci.SYSTEMS:
            left_out = {e.id for e in ci.of(listed, "notrun", system)} | set(ci.not_started(system, listed))
            self.assertEqual(set(ci.modules(system, True, listed)), set(ci.all_modules()) - left_out)
            self.assertTrue(ci.modules(system, False, listed))

    def test_the_list_names_real_tests(self):
        """Each entry's module, class and test is in the sources (a class or test may be inherited: then its name)."""
        for e in ci.entries():
            module, *names = e.id.split(".")
            text = (ci.TESTS / f"{module}.py").read_text(encoding="utf-8")
            for name in names:
                self.assertRegex(text, rf"\b(class|def) {name}\b", e.id)

    def test_a_bad_line_is_refused(self):
        for line in ("notrun linux test_a", "notrun linux test_a | ", "gone linux test_a | x", "skip mac test_a | x"):
            with self.assertRaises(ValueError):
                ci.entries(line)


class VerdictTest(unittest.TestCase):
    listed = ci.entries("skip linux test_a.Case | known\nxfail any test_a.Old.test_x | known\n")

    def check(self, planned, reports, system="linux"):
        return ci.problems(planned, reports, self.listed, system)

    def test_clean(self):
        self.assertEqual(self.check(["test_a", "test_b"], [report("test_a"), report("test_b")]), [])

    def test_missing_twice_and_unplanned(self):
        bad = self.check(["test_a", "test_b"], [report("test_a"), report("test_a"), report("test_c")])
        self.assertEqual(len(bad), 3)

    def test_failed_and_empty(self):
        self.assertEqual(len(self.check(["test_a"], [report("test_a", ok=False, ran=0)])), 2)

    def test_skips(self):
        known = report("test_a", skipped=[["test_a.Case.test_1 (n=2)", "r"], ["setUpClass (test_a.Case)", "r"]])
        self.assertEqual(self.check(["test_a"], [known]), [])
        self.assertEqual(len(self.check(["test_a"], [known], "windows")), 2)
        self.assertEqual(len(self.check(["test_a"], [report("test_a", skipped=[["test_a.CaseB.test_1", "r"]])])), 1)

    def test_expected_failures_and_stale_entries(self):
        self.assertEqual(self.check(["test_a"], [report("test_a", xfailed=["test_a.Old.test_x"])]), [])
        self.assertEqual(len(self.check(["test_a"], [report("test_a", xfailed=["test_a.Old.test_y"], stale=["z"])])), 2)

    def test_jobs(self):
        plan = {"result": "success", "outputs": {"radio": "false", "kernels": "true"}}
        skipped = {"result": "skipped", "outputs": {}}
        self.assertEqual(ci.job_problems({"plan": plan, "radio": skipped}), [])
        self.assertEqual(len(ci.job_problems({"plan": plan, "kernels": skipped})), 1)
        self.assertEqual(len(ci.job_problems({"plan": {"result": "failure", "outputs": {}}, "radio": skipped})), 2)
        self.assertEqual(len(ci.job_problems({"plan": plan, "linux": {"result": "cancelled"}})), 1)


class WorkerTest(unittest.TestCase):
    """run_tests.py's worker: the tests left out, and the report; no report when the process dies."""
    SOURCE = ("import os, unittest\n"
              "class A(unittest.TestCase):\n"
              "    def test_ok(self): pass\n"
              "    def test_left_out(self): self.fail()\n"
              "    def test_skip(self): self.skipTest('why')\n"
              "class B(unittest.TestCase):\n"
              "    @classmethod\n"
              "    def setUpClass(cls): raise RuntimeError('left out: not even set up')\n"
              "    def test_1(self): pass\n")

    def run_worker(self, name, source, leave_out):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, name + ".py").write_text(source, encoding="utf-8")
            env = dict(os.environ, BNGE_TEST_REPORT=tmp, BNGE_TEST_LEAVE_OUT=json.dumps(leave_out))
            env.pop("BNGE_QUALITY_GATE", None)
            rc = subprocess.run([sys.executable, str(ROOT / "tools" / "run_tests.py"), "--worker", name, "60"], cwd=tmp,
                                env=env, capture_output=True).returncode
            return rc, ci.load(tmp)

    def test_report(self):
        rc, reports = self.run_worker("test_made_up", self.SOURCE, ["test_made_up.B", "test_made_up.A.test_left_out",
                                                                   "test_made_up.Gone", "test_other.A"])
        self.assertEqual((rc, len(reports)), (0, 1))
        r = reports[0]
        self.assertEqual((r["ok"], r["ran"], r["stale"]), (True, 2, ["test_made_up.Gone"]))
        self.assertEqual(r["skipped"], [["test_made_up.A.test_skip", "why"]])

    def test_a_crash_leaves_no_report(self):
        rc, reports = self.run_worker("test_made_up", self.SOURCE.replace("self.fail()", "os._exit(0)"), [])
        self.assertEqual(reports, [])


class ChangesTest(unittest.TestCase):
    def test_unknown_or_shared_runs_all(self):
        for changed in (None, [], [".github/workflows/quality.yml"], ["tools/ci_tests.py"]):
            self.assertTrue(all(ci.wanted_jobs(changed).values()), changed)

    def test_filters(self):
        self.assertEqual(ci.wanted_jobs(["server/roads.py"]), {"radio": False, "wxrelay": False, "kernels": True})
        self.assertEqual(ci.wanted_jobs(["README.md", "docs/a/b.txt"]), {"radio": False, "wxrelay": False, "kernels": False})
        self.assertTrue(ci.wanted_jobs(["server/tests/fixtures/x.md"])["kernels"])
        self.assertTrue(ci.wanted_jobs(["native/radio/src/lib.rs"])["radio"])

    def test_the_filtered_crates_use_nothing_outside_their_paths(self):
        for job, crates in {"radio": ("native/radio", "native/weathersynth"), "wxrelay": ("native/wxrelay",)}.items():
            for crate in crates:
                tracked = ci.git("ls-files", "-z", "--", f"{crate}/*.rs", f"{crate}/*.toml").split("\0")
                for name in filter(None, tracked):
                    text = (ROOT / name).read_text(encoding="utf-8")
                    found = re.findall(r'"((?:\.\./)+[^"\s]+)"', text)
                    for ref in found:
                        # (a path is relative to the source file, or to the crate)
                        spots = [os.path.normpath(os.path.join(base, ref)).replace(os.sep, "/")
                                 for base in (os.path.dirname(name), crate)]
                        outside = [s for s in spots if not s.startswith("..") and (ROOT / s).exists()
                                   and not (s + "/").startswith(ci.JOBS[job])]
                        self.assertEqual(outside, [], f"{name}: {ref}")


class DepinfoTest(unittest.TestCase):
    def test_a_source_outside_the_key_is_named(self):
        root = os.path.join(tempfile.gettempdir(), "repo")
        inside, outside = (os.path.join(root, *p) for p in (("native", "a.rs"), ("server", "table.json")))
        line = f"{os.path.join(root, 'lib.so')}: {inside} {os.path.join(tempfile.gettempdir(), 'other', 'x.rs')}"
        self.assertEqual(ci.outside_inputs(line + "\n", root), [])
        self.assertEqual(ci.outside_inputs(f"{line} {outside}\n", root), ["server/table.json"])


if __name__ == "__main__":
    unittest.main()
