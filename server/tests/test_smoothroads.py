"""Smooth roads (smoothroads.py): python -m unittest discover -s server/tests -p test_smoothroads.py"""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import experimental  # noqa: E402
import revisit  # noqa: E402
import smoothroads  # noqa: E402
import srvrestart  # noqa: E402

LOAD = """
import sys
sys.path.insert(0, sys.argv[1])
import smoothroads
want = [what for parts in smoothroads.HOOKS.values() for what, _fn in parts]
for name in list(smoothroads.HOOKS):
    __import__(name)
got = dict(smoothroads.REPORT)
assert not smoothroads.HOOKS or not smoothroads.on(), smoothroads.HOOKS
print(sorted(w for w in want if got.get(w) != "on"), len(want))
"""


# Real roads of the drivability test's places with the switch on: an error a part met and went on from, or Earth planning a cell again
# without it. Both are only logged, so nothing else would notice that something here no longer fits the pipeline.
CAUGHT = """
import logging, sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
met = []
class Seen(logging.Handler):
    def emit(self, r):
        e = sys.exc_info()[1]
        if "fallback" in r.getMessage() or (e is not None and r.name == "earthd.smoothroads"):
            met.append(r.getMessage()[:200])
if __name__ == "__main__":
    logging.getLogger().addHandler(Seen())
    logging.getLogger("earthd.smoothroads").setLevel(logging.DEBUG)
    import drivability
    for name in sys.argv[2:]:
        drivability.measure(name)
    print(met)
"""


def run(args, **env):
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("BNE_", "BNGE_"))}
    return subprocess.run([sys.executable, "-X", "utf8", *args], env={**keep, **env}, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)


class RulesTest(unittest.TestCase):
    def test_on_stand_ins(self):
        r = run([str(HERE / "tests" / "smoothroads_cases.py")])
        self.assertEqual(r.returncode, 0, "\n".join(ln for ln in r.stdout.splitlines() if ln.startswith("FAIL")) + r.stderr[-2000:])
        self.assertIn("failed: 0", r.stdout)

    def test_every_part_finds_what_it_changes(self):
        """A function a part wraps that was renamed or removed: the part would be left out without a test failing."""
        r = run(["-c", LOAD, str(HERE)], **smoothroads.env_for({smoothroads.KEY: True}))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertRegex(r.stdout, r"^\[\] \d\d")

    def test_no_part_fails_on_real_roads(self):
        for guard in ("off", "on"):
            with self.subTest(guard=guard):
                r = run(["-c", CAUGHT, str(HERE), "riva_gardesana", "vienna_mooslacken_1083"], BNE_GRADE_GUARD=guard,
                        **smoothroads.env_for({smoothroads.KEY: True}))
                self.assertEqual(r.returncode, 0, r.stderr[-2000:])
                self.assertEqual(r.stdout.strip().splitlines()[-1], "[]")

    def test_off_touches_nothing(self):
        r = run(["-c", LOAD, str(HERE)])
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        off, n = re.match(r"\[(.*)\] (\d+)", r.stdout).groups()
        self.assertEqual(len(off.split(",")), int(n))


class SettingTest(unittest.TestCase):
    def applied(self, settings, **env):
        experimental.apply(env, None, d=settings)
        return env

    def test_off_adds_nothing(self):
        for d in ({}, {"smoothRoads": False}, {"smoothRoads": "yes"}):
            self.assertFalse(set(self.applied(d)) & {smoothroads.ENV, *smoothroads.BUILD}, d)

    def test_on_sets_the_switches(self):
        env = self.applied({"smoothRoads": True}, BNE_GRADE_MAJOR="60")
        self.assertEqual(env[smoothroads.ENV], "on")
        self.assertEqual({k: env[k] for k in smoothroads.BUILD}, {**smoothroads.BUILD, "BNE_GRADE_MAJOR": "60"}, "one set by hand stays")
        self.assertTrue(revisit.keyed_env(smoothroads.ENV) and all(revisit.keyed_env(k) for k in smoothroads.BUILD))
        self.assertEqual(revisit.keyed_value(smoothroads.ENV, "on"), "BNE_SMOOTH_ROADS=on@v1")

    def test_not_by_hand_off_nor_with_the_revamped_roads(self):
        self.assertNotIn("BNE_GRADE_MAJOR", self.applied({"smoothRoads": True}, BNE_SMOOTH_ROADS="off"))
        env = self.applied({"smoothRoads": True, "expRoadRevamp": True})
        self.assertFalse(set(env) & {smoothroads.ENV, *smoothroads.BUILD})
        part = srvrestart.supervisor_part({"smoothRoads": True, "expRoadRevamp": True}, env, {})
        self.assertFalse(part["values"]["smoothRoads"])
        self.assertIn("smoothRoads", part["fixed"])

    def test_the_restart_button_sees_it(self):
        env = self.applied({"smoothRoads": True})
        srvrestart.supervisor_env(env, {"smoothRoads": True})
        now, fixed = srvrestart.start_view(None, env, settings={})
        self.assertTrue(now["smoothRoads"])
        self.assertNotIn("smoothRoads", fixed)
        self.assertFalse(srvrestart.view({})["smoothRoads"])


if __name__ == "__main__":
    unittest.main()
