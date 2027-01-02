"""Smooth roads (smoothroads.py): python -m unittest discover -s server/tests -p test_smoothroads.py"""
import json
import os
import re
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import experimental  # noqa: E402
import plancache  # noqa: E402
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
def block_ground(name):
    # the ground as a terrain block has it, with the store of bridges its worker keeps: measure asks the roads without one
    import types
    import numpy as np
    import blockworker, grading, roads
    with drivability.replay(name) as (site, grader):
        cell = lambda k: site.cells.get(str(k))
        elev = lambda la, lo: grader.apply(la, lo, site.sample(la, lo), grading.ROAD_LIFT)
        bridges, tunnels = roads.BridgeProfiles(site.frame, cell, elev), drivability._tunnels(site, grader, elev)
        was = blockworker._st, blockworker._chain_store
        blockworker._st, blockworker._chain_store = (lambda: bridges), (lambda *a: types.SimpleNamespace(store_at=lambda la, lo: bridges))
        try:
            e, n = np.meshgrid(np.arange(-200.0, 201.0, 2.0), np.arange(-200.0, 201.0, 2.0))
            la, lo, _ = site.frame.enu_to_geodetic(e.ravel(), n.ravel(), 0.0)
            z = np.asarray(elev(la, lo), np.float64)
            got = np.asarray(roads._block_ground_cut(tunnels, cell, site.frame, la, lo, z, (-200, -200, 200, 200), elev))
        finally:
            blockworker._st, blockworker._chain_store = was
    return int((np.abs(got - z) > 1e-6).sum())
if __name__ == "__main__":
    logging.getLogger().addHandler(Seen())
    logging.getLogger("earthd.smoothroads").setLevel(logging.DEBUG)
    import drivability
    for name in sys.argv[2:]:
        drivability.measure(name)
    print("moved", [block_ground(name) for name in sys.argv[2:]])
    print(met)
"""


# The heights of real places with the switch on: the ground on a grid, then every bridge's and tunnel's profile.
HEIGHTS = """
import sys
import numpy as np
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
import drivability, grading, roads
from test_bake_formats import pack_heights
from test_smoothroads import GRID_M, GRID_STEP_M

def heights(name):
    with drivability.replay(name) as (site, grader):
        cell = lambda k: site.cells.get(str(k))
        elev = lambda la, lo: grader.apply(la, lo, site.sample(la, lo), grading.ROAD_LIFT)
        at = np.arange(-GRID_M, GRID_M + 1, GRID_STEP_M)
        e, n = np.meshgrid(at, at)
        la, lo, _ = site.frame.enu_to_geodetic(e.ravel(), n.ravel(), 0.0)
        out = [np.asarray(elev(la, lo), np.float64)]
        for profiles in (roads.BridgeProfiles(site.frame, cell, elev), drivability._tunnels(site, grader, elev)):
            out += [np.asarray(q[3], np.float64) for q in profiles.parts(list(site.cells.values()), (-GRID_M, -GRID_M, GRID_M, GRID_M))]
    return np.concatenate(out)

if __name__ == "__main__":
    for name in sys.argv[2:]:
        print("heights", name, pack_heights(heights(name)), flush=True)
"""
GRID_M, GRID_STEP_M = 200.0, 8.0
# The ground of a point is the same whichever points are asked with it (test_drivability's, with the switch on)
BATCH = """
import sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
import drivability
if __name__ == "__main__":
    print([(name, f) for name in sys.argv[2:] for f in drivability.batch_faults(name) if "ground" in f.split(":")[0]])
"""
ORDER = """
import sys
from concurrent.futures import ProcessPoolExecutor
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
import drivability
if __name__ == "__main__":
    ways = ({"threads": 16}, {"approach": (0.0, 600.0)}, {"approach": (600.0, 0.0)})
    with ProcessPoolExecutor(4) as pool:
        runs = [(name, way, pool.submit(drivability.measure, name, **way))
                for name in ("silistra_936", "vienna_s1_breitenleer_1083", "perth_915", "a5_underpass") for way in ({}, *ways)]
        first = {name: run.result() for name, way, run in runs if not way}
        print([(name, way) for name, way, run in runs if run.result() != first[name]])
"""
GOLDEN = Path(__file__).parent / "golden" / "smooth_roads.json"
GOLDEN_SITES = ("riva_gardesana", "vienna_mooslacken_1083", "a5_underpass", "torbole_adige_tunnel", "vienna_a23_1083", "casagranda_bridge",
                "boston_bowker", "boston_storrow_massave", "paris_maillot_ax_1083", "italy_967")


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


class GoldenTest(unittest.TestCase):
    """What the switch makes of real places (GOLDEN), with the numbers its plans are kept under: plans are read without the code hash, so
    a change of smoothroads.py that moves them must bump its number in revisit.SWITCH_VERSIONS (or plancache.PLANS_FORMAT), or players
    would go on with the old ones. Then BNGE_UPDATE_GOLDEN=1 stores the new heights (as test_bake_formats)."""

    def test_heights_move_only_with_their_number(self):
        from test_bake_formats import heights_differ, unpack_heights
        fmt = f"{plancache.PLANS_FORMAT}.{revisit.SWITCH_VERSIONS[smoothroads.ENV]}"
        got = {}
        with ThreadPoolExecutor(3) as pool:
            for r in pool.map(lambda n: run(["-c", HEIGHTS, str(HERE), *GOLDEN_SITES[n::3]], **smoothroads.env_for({smoothroads.KEY: True})),
                              range(3)):
                self.assertEqual(r.returncode, 0, r.stderr[-2000:])
                got.update(ln.split()[1:] for ln in r.stdout.splitlines() if ln.startswith("heights "))
        self.assertEqual(set(got), set(GOLDEN_SITES))
        want = json.loads(GOLDEN.read_text("utf-8")) if GOLDEN.exists() else {"format": None, "heights": {}}
        moved = {name: why for name, z in got.items() if name in want["heights"]
                 for why in [heights_differ(unpack_heights(z), unpack_heights(want["heights"][name]))] if why}
        if want["format"] == fmt:
            self.assertFalse(moved, f"the plans changed under format {fmt}: bump revisit.SWITCH_VERSIONS[{smoothroads.ENV!r}], then run "
                                    "with BNGE_UPDATE_GOLDEN=1")
        if os.environ.get("BNGE_UPDATE_GOLDEN"):
            GOLDEN.write_text(json.dumps({"format": fmt, "heights": got}, indent=1, sort_keys=True) + "\n", "utf-8", newline="\n")
            return
        self.assertEqual(want["format"], fmt, "no golden of this format yet: run with BNGE_UPDATE_GOLDEN=1")
        self.assertEqual(set(want["heights"]), set(got), "another set of places: run with BNGE_UPDATE_GOLDEN=1")


class OrderTest(unittest.TestCase):
    """The same place comes out the same whatever is planned first and however many cells at once (test_drivability's, with the switch
    on): of two cells' copies of a bridge the one read first used to count."""

    def test_threads_and_approach_change_nothing(self):
        r = run(["-c", ORDER, str(HERE)], **smoothroads.env_for({smoothroads.KEY: True}))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(r.stdout.strip().splitlines()[-1], "[]")


class BatchTest(unittest.TestCase):
    """The ground kept over tunnels was written to the points of another cell, metres off, and hung on the tunnels near any point asked."""

    def test_the_ground_hangs_on_no_other_point(self):
        r = run(["-c", BATCH, str(HERE), "a5_underpass", "casagranda_portal", "paris_maillot_1083"],
                **smoothroads.env_for({smoothroads.KEY: True}))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(r.stdout.strip().splitlines()[-1], "[]")


class SettingTest(unittest.TestCase):
    def applied(self, settings, **env):
        experimental.apply(env, None, d=settings)
        return env

    def test_off_adds_nothing(self):
        for d in ({}, {"smoothRoads": False}, {"smoothRoads": "yes"}):
            self.assertFalse(set(self.applied(d)) & {smoothroads.ENV, *smoothroads.BUILD}, d)

    def test_the_launcher_loads_no_numpy_for_it(self):
        r = run(["-c", "import sys; sys.path.insert(0, sys.argv[1]); import smoothroads, srvrestart; "
                       "print([m for m in ('numpy', 'earthfast', 'dnp', 'dmath') if m in sys.modules])", str(HERE)])
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(r.stdout.strip(), "[]")

    def test_on_sets_the_switches(self):
        env = self.applied({"smoothRoads": True}, BNE_GRADE_MAJOR="60")
        self.assertEqual(env[smoothroads.ENV], "on")
        self.assertEqual({k: env[k] for k in smoothroads.BUILD}, {**smoothroads.BUILD, "BNE_GRADE_MAJOR": "60"}, "one set by hand stays")
        self.assertTrue(revisit.keyed_env(smoothroads.ENV) and all(revisit.keyed_env(k) for k in smoothroads.BUILD))
        self.assertEqual(revisit.keyed_value(smoothroads.ENV, "on"), "BNE_SMOOTH_ROADS=on@v4")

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
