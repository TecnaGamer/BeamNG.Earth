"""tq527: the tail trace is trace-only: teleport_time.gov_line formats the governor snapshot, and every trace call in the
mod sits behind one module-local boolean (checked on the source: Lua has no harness that runs in the gate)."""
import os
import re
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
EXT = os.path.join(ROOT, "mod", "beamng_earth", "lua", "ge", "extensions", "beamngEarth")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import teleport_time  # noqa: E402


def lua(name):
    with open(os.path.join(EXT, name), encoding="utf-8") as f:
        return f.read().splitlines()


class GovLineTest(unittest.TestCase):
    def test_fields(self):
        s = {"gov": {"no": {"cdaeTex256:reserve": 3, "a:tokens": 1}, "reserveYields": 2, "midYields": 4, "engineDebt": 1.5,
                     "tokens": 7, "loading": True, "due": False, "cover": "x",
                     "est": {"roadSurf": 2.0, "roadCol": 1.0, "cdae": 9.0}}, "farGroups": 5, "farCapWaits": 6}
        line = teleport_time.gov_line(s)
        for want in ("a:tokens=1,cdaeTex256:reserve=3", "reserveYields=2", "midYields=4", "debt=1.5", "tokens=7",
                     "loading=True", "due=False", "roadCol=1.0,roadSurf=2.0", "farGroups=5", "capWaits=6"):
            self.assertIn(want, line)
        self.assertNotIn("cdae=", line)

    def test_empty_snapshot(self):
        self.assertIn("farGroups=None", teleport_time.gov_line({}))


class GuardTest(unittest.TestCase):
    def calls(self, name, fn):
        out = []
        for i, ln in enumerate(lua(name)):
            if re.search(r"\b" + fn + r"\(", ln) and "function" not in ln:
                out.append((i, ln))
        return out

    def test_every_call_site_is_guarded(self):
        for name, fn in (("roads.lua", "traceWalk"), ("farfield.lua", "traceGroup"), ("farfield.lua", "traceRefused")):
            sites = self.calls(name, fn)
            self.assertEqual(len(sites), 1, (name, fn))
            self.assertRegex(sites[0][1], r"(if|elseif) traceTail\b", (name, fn))

    def test_flag_defaults_off(self):
        for name in ("roads.lua", "farfield.lua"):
            self.assertIn("local traceTail = false", lua(name))


if __name__ == "__main__":
    unittest.main()
