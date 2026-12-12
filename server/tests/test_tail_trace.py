"""tq527: the tail trace is trace-only: teleport_time.gov_line formats the governor snapshot, and every trace call in the
mod sits behind one module-local boolean (checked on the source: Lua has no harness that runs in the gate)."""
import os
import re
import shutil
import subprocess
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


# the exact guard lines (not just "mentions the flag": `if traceTail or true then` must fail)
GUARD = {
    ("roads.lua", "traceWalk"): r"^\s*if M\.traceTail then M\.traceWalk\(q\.what, kind, ms, lane, #walkQ\) end\s*$",
    ("farfield.lua", "traceGroup"): r"^\s*elseif traceTail and not blocked then traceGroup\(g\)\s*$",
    ("farfield.lua", "traceRefused"): r"^\s*if traceTail then traceRefused\(gov\) end\s*$",
    ("farfield.lua", "traceBaseline"): r"^\s*if traceBase then traceBaseline\(gov\) end\s*$",
}
LUAC = shutil.which("luac")
LUAJIT = shutil.which("luajit")
# luac (5.x) counts _ENV as an upvalue where LuaJIT does not: LuaJIT's limit is 60, so luac's is 61 (dev's M.update: 61)
LUAC_LIMIT = 61


def upvalues(name, header):
    """upvalue count luac -l -l reports for the function whose source line starts with `header`."""
    path = os.path.join(EXT, name)
    start = next(i + 1 for i, ln in enumerate(lua(name)) if ln.startswith(header))
    out = subprocess.run([LUAC, "-l", "-l", "-o", os.devnull, path], capture_output=True, text=True, check=True).stdout
    m = re.search(r"^function <[^>]*:%d,\d+>.*?^upvalues \((\d+)\)" % start, out, re.S | re.M)
    return int(m.group(1))


class UpvalueTest(unittest.TestCase):
    """LuaJIT fails a module that has a function with more than 60 upvalues, at load (luac does not enforce it)."""

    @unittest.skipUnless(LUAC, "luac missing")
    def test_update_upvalues_not_over_the_limit(self):
        for name in ("roads.lua", "farfield.lua"):
            n = upvalues(name, "function M.update(")
            self.assertLessEqual(n, LUAC_LIMIT, (name, n))

    @unittest.skipUnless(LUAJIT, "luajit missing")
    def test_modules_load_in_luajit(self):
        for name in ("roads.lua", "farfield.lua"):
            r = subprocess.run([LUAJIT, "-bl", os.path.join(EXT, name)], capture_output=True, text=True)  # (parse only)
            self.assertEqual(r.returncode, 0, r.stderr)


class ArgsTest(unittest.TestCase):
    def parse(self, *argv):
        sys.argv = ["teleport_time", "1,2", *argv]
        import argparse
        seen = {}
        real = argparse.ArgumentParser.parse_args

        def grab(self, *a, **k):
            seen["ns"] = real(self, *a, **k)
            raise SystemExit(0)
        argparse.ArgumentParser.parse_args = grab
        try:
            with self.assertRaises(SystemExit):
                teleport_time.main()
        finally:
            argparse.ArgumentParser.parse_args = real
        return seen["ns"]

    def test_t_still_means_timeout(self):
        self.assertEqual(self.parse("--t", "30").timeout, 30)
        self.assertEqual(self.parse("--ti", "31").timeout, 31)
        self.assertTrue(self.parse("--trace-tail").trace_tail)

    def test_untraced_poll_keeps_the_schema(self):
        keys = re.findall(r"(\w+) = ", teleport_time.LUA.split("jsonEncode(")[1])
        self.assertEqual(keys, ["anchor", "farDone", "farQueued", "live", "roadTiles", "roadQ", "walkQ", "buildings", "roads",
                                "treePending", "backlog", "status"])
        extra = teleport_time.LUA_TRACE.replace(teleport_time.LUA, "")
        self.assertIn("gov = s.governor", teleport_time.LUA_TRACE)
        self.assertNotIn("gov", teleport_time.LUA)
        self.assertEqual(teleport_time.LUA_TRACE.replace(", gov = s.governor, farGroups = f.groups, farCapWaits = f.capWaits", ""),
                         teleport_time.LUA, extra)

    def run_main(self, *flags, fail=None):
        """fail: (marker, after) -- the mcp call whose code has `marker` runs (the game applies it) and then raises."""
        import io
        calls, traced, out = [], [], io.StringIO()
        self.calls_seen = calls
        sample = {"farDone": True, "farQueued": 0, "roadTiles": 40, "roadQ": 0, "walkQ": 0, "treePending": 0, "backlog": 0,
                  "status": "x", "buildings": 0, "gov": {}}

        def fake_poll(trace=False):
            traced.append(trace)
            return dict(sample, anchor=len(traced))
        clock = iter(x * 0.01 for x in range(100000))
        saved = (teleport_time.mcp.call, teleport_time.poll, teleport_time.time.sleep, teleport_time.time.time,
                 sys.argv, sys.stdout)
        def fake_call(tool, args):
            calls.append(args["code"])
            if fail and fail in args["code"]:
                raise OSError("timed out")
            return "ok"
        teleport_time.mcp.call = fake_call
        teleport_time.poll = fake_poll
        teleport_time.time.sleep = lambda s: None
        teleport_time.time.time = lambda: next(clock)
        sys.argv = ["teleport_time", "1,2", "--timeout", "100", *flags]
        sys.stdout = out
        err = io.StringIO()
        saved_err, sys.stderr = sys.stderr, err
        try:
            teleport_time.main()
        finally:
            sys.stderr = saved_err
            self.err = err.getvalue()
            (teleport_time.mcp.call, teleport_time.poll, teleport_time.time.sleep, teleport_time.time.time,
             sys.argv, sys.stdout) = saved
        return calls, traced, out.getvalue()

    def test_trace_is_switched_on_then_off_and_prints_while_settling(self):
        calls, traced, out = self.run_main("--trace-tail")
        self.assertIn("setTraceTail(true)", calls[0])
        self.assertIn("setTraceTail(false)", calls[-1])
        self.assertTrue(all(traced))
        # a gov line per poll: the first, then every settling poll
        self.assertEqual(out.count("gov no["), len(traced) - 1, out)
        self.assertGreater(len(traced), 4)

    def test_enable_that_times_out_still_gets_its_disable(self):
        with self.assertRaises(OSError):
            self.run_main("--trace-tail", fail="setTraceTail(true)")
        self.assertIn("setTraceTail(false)", self.calls_seen[-1])

    def test_failed_disable_keeps_the_report_and_warns(self):
        import json, tempfile, os
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "out.json")
        calls, traced, out = self.run_main("--trace-tail", "--json", path, fail="setTraceTail(false)")
        self.assertIn("setTraceTail(false)", calls[-1])
        self.assertIn("WARNING: trace flags may still be on", self.err)
        with open(path) as f:
            rep = json.load(f)
        self.assertIn("settled", rep["marks"])
        self.assertIn('"settled"', out.strip().splitlines()[-1])

    def test_untraced_run_does_not_touch_the_trace(self):
        calls, traced, out = self.run_main()
        self.assertFalse(any("TraceTail" in c for c in calls))
        self.assertFalse(any(traced))
        self.assertNotIn("gov no[", out)


class GuardTest(unittest.TestCase):
    def calls(self, name, fn):
        out = []
        for i, ln in enumerate(lua(name)):
            if re.search(r"\b" + fn + r"\(", ln) and "function" not in ln:
                out.append((i, ln))
        return out

    def test_every_call_site_is_guarded(self):
        for name, fn in (("roads.lua", "traceWalk"), ("farfield.lua", "traceGroup"), ("farfield.lua", "traceRefused"),
                         ("farfield.lua", "traceBaseline")):
            sites = self.calls(name, fn)
            self.assertEqual(len(sites), 1, (name, fn))
            self.assertRegex(sites[0][1], GUARD[(name, fn)], (name, fn))

    def test_flag_defaults_off(self):
        self.assertIn("M.traceTail = false", lua("roads.lua"))
        self.assertIn("local traceTail = false", lua("farfield.lua"))
        self.assertTrue(any(ln.startswith("local traceBase = false") for ln in lua("farfield.lua")))
        self.assertNotRegex("\n".join(lua("roads.lua")), r"^local\s+(traceTail|traceWalk)\b".replace("^", r"(?m)^"))


if __name__ == "__main__":
    unittest.main()
