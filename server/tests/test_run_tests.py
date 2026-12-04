"""tools/run_tests.py --changed: the test modules a change can affect (run_tests.affected), on the repository's own tree
(#396: a pull request runs these and drivability, not the whole suite)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools"))
import run_tests  # noqa: E402


class AffectedTest(unittest.TestCase):

    def test_a_module_s_importers(self):
        got = run_tests.affected(["server/portals.py"])
        self.assertIn("test_portals", got)
        self.assertIn("test_tunnels", got)
        self.assertNotIn("test_seatiles", got, "not through the server's own modules: they import one another round")

    def test_a_package_module(self):
        got = run_tests.affected(["server/grade3d/laws.py"])
        self.assertIn("test_grade3d_laws", got)
        self.assertIn("test_grade3d_solve", got)

    def test_through_the_tests_own_helpers(self):
        # (test_drivability imports drivability, a helper, which imports interchanges)
        self.assertIn("test_drivability", run_tests.affected(["server/tests/interchanges.py"]))

    def test_a_data_file_by_its_name(self):
        got = run_tests.affected(["server/tests/golden/bake_formats.json"])
        self.assertEqual([m for m in got if m != "test_run_tests"], ["test_bake_formats"])     # (and this one, naming it)

    def test_a_test_module_itself(self):
        self.assertEqual(run_tests.affected(["server/tests/test_portals.py"]), ["test_portals"])

    def test_the_native_sources_are_fast(self):
        self.assertEqual(run_tests.affected(["native/earthfast/src/lib.rs"]), run_tests.affected(["server/fast.py"]))

    def test_the_runner_and_conftest_every_module(self):
        n = len([f for f in os.listdir(HERE) if f.startswith("test_") and f.endswith(".py")])
        self.assertEqual(len(run_tests.affected(["server/tests/conftest.py"])), n)
        self.assertEqual(len(run_tests.affected(["tools/run_tests.py"])), n)
        self.assertEqual(len(run_tests.affected(["server/tests/bnge_timeouts.py"])), n, "conftest's hooks are its")

    def test_nothing_for_a_file_no_test_reaches(self):
        self.assertEqual(run_tests.affected(["docs/" + "no_such_" + "page.md"]), [])       # (named nowhere, here too)


if __name__ == "__main__":
    unittest.main()
