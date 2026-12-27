"""The interchange replays (tests/interchanges.py) run offline, and what they measure today holds.

The solver switch (BNE_INTERCHANGE, crossings.ON) is read at import, so each mode runs in its own process.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import geodesy  # noqa: E402
import interchanges  # noqa: E402
import mapgeom  # noqa: E402


def replay(name, interchange):
    env = dict(os.environ)
    env.pop("BNE_INTERCHANGE", None)
    if interchange:
        env["BNE_INTERCHANGE"] = "1"
    out = subprocess.run([sys.executable, str(HERE / "interchanges.py"), name], env=env, capture_output=True,
                         text=True, timeout=600, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


class FixturesTest(unittest.TestCase):
    def test_every_site_loads(self):
        for name in interchanges.SITES:
            with self.subTest(name):
                site = interchanges.load(name)
                self.assertTrue(site.cells)
                z = site.sample([site.origin[0]], [site.origin[1]])
                self.assertTrue(abs(float(z[0])) < 9000)


class CutToHeightsTest(unittest.TestCase):
    """#995: a road ends where the captured heights do. Past them each place read the height of the capture's edge, and
    Casagranda's tunnel, solved on those, moved 42 m from its place."""

    def setUp(self):
        self.frame = geodesy.EnuFrame(45.0, 10.0)

    def cell(self, lines, **more):
        """One cell's arrays of the roads lines [(k, 2) m in the frame], their ranges over all of each but for more's."""
        ll = [np.c_[tuple(np.asarray(v) for v in self.frame.enu_to_geodetic(*np.asarray(xy, float).T, 0.0)[1::-1])] for xy in lines]
        f = mapgeom.build("roads", np.array(["road%d" % i for i in range(len(lines))]), [(mapgeom.LINE, [[v]]) for v in ll])
        f.own, f.clipped = np.ones(len(lines), bool), np.zeros(len(lines), bool)
        f.attrs["name"] = np.array(["n%d" % i for i in range(len(lines))])
        for k, rows in more.items():
            if k == "osm_lane_parts":
                f.attrs[k] = np.empty(len(lines), object)
                f.attrs[k][:] = rows
            else:
                f.rules[k] = mapgeom.rule_table(rows)
        return f.to_arrays("c.")

    def cut(self, data, half=1000.0):
        f = mapgeom.Features.from_arrays("roads", interchanges._cut_to_heights(data, "c.", self.frame, half), "c.")
        return f, [np.c_[self.frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)[:2]] for i in range(len(f)) for ll in [f.parts(i)[0][0]]]

    def test_a_road_inside_is_as_it_was(self):
        data = self.cell([[(-900, 0), (900, 0)]], flags=[(0, "is_bridge", (0.2, 0.3))])
        self.assertIs(interchanges._cut_to_heights(data, "c.", self.frame, 1000.0), data)

    def test_what_the_map_says_of_a_road_stays_where_it_is(self):
        # (4000 m of road, its middle half inside: a bridge at -200..0 m, a node at +400 m, one at each end, past the heights)
        data = self.cell([[(0, 0), (0, 10)], [(-2000, 0), (-300, 0), (2000, 0)]], osm_lane_parts=[None, [(0.0, 0.2, "a", {}), (0.2, 0.6, "b", {}), (0.6, 1.0, "c", {})]],
                         flags=[(1, "is_bridge", (0.45, 0.5)), (1, "is_tunnel", (0.0, 0.1))], connectors=[(0, "x", (0.0, 0.0)), (1, "s", (0.0, 0.0)), (1, "m", (0.6, 0.6)), (1, "e", (1.0, 1.0))])
        f, xy = self.cut(data)
        self.assertEqual(f.ids.tolist(), ["road0", "road1"])
        np.testing.assert_allclose(xy[1], [(-1000, 0), (-300, 0), (1000, 0)], atol=0.2)       # (straight in degrees)
        r = f.rules["flags"]
        self.assertEqual((r.feature.tolist(), r.value.tolist()), ([1], ["is_bridge"]))
        np.testing.assert_allclose(np.r_[r.start, r.end] * 2000 - 1000, [-200, 0], atol=0.2)
        r = f.rules["connectors"]
        self.assertEqual((r.feature.tolist(), r.value.tolist()), ([0, 1], ["x", "m"]))
        np.testing.assert_allclose(np.r_[r.start[1], r.end[1]] * 2000 - 1000, [400, 400], atol=0.2)
        got = f.attrs["osm_lane_parts"]
        self.assertIsNone(got[0])
        self.assertEqual([g[2] for g in got[1]], ["b", "c"])
        np.testing.assert_allclose([g[:2] for g in got[1]], [(0.0, 0.7), (0.7, 1.0)], atol=1e-5)

    def test_a_road_that_comes_back_is_two(self):
        f, xy = self.cut(self.cell([[(900, -1500), (900, 500), (1500, 500), (1500, 0), (0, 0)], [(1200, 0), (1200, 90)]]))
        self.assertEqual((f.ids.tolist(), f.attrs["name"].tolist()), (["road0", "road0~2"], ["n0", "n0"]))      # (the second is outside whole)
        np.testing.assert_allclose(xy[0], [(1000, 0), (0, 0)], atol=0.2)
        np.testing.assert_allclose(xy[1], [(900, -1000), (900, 500), (1000, 500)], atol=0.2)

    def test_a_lane_section_goes_on_from_its_road(self):
        prof = dict(offset=0.0, end_off=(1.0, 2.0), reach=[3.0, 4.0], ends=[0.5, 0.25], length=4000.0, phase=70.0, stations=[0.0, 2500.0, 4000.0],
                    line=[[0.0, 0.0], [2.5, 0.0], [4.0, 0.0]])
        got = interchanges._profile_between(prof, 0.25, 1.0)
        self.assertEqual(got, dict(prof, end_off=(0.0, 2.0), reach=[0.0, 4.0], ends=[1.0, 0.25], length=3000.0, phase=1070.0,
                                   stations=[0.0, 1500.0, 3000.0], line=[[1.0, 0.0], [2.5, 0.0], [4.0, 0.0]]))

    def test_no_road_of_a_replay_is_past_its_heights(self):
        site = interchanges.load("castlegar_939", keep_m=600.0)         # (its railway runs 20 km down the valley)
        for f in site.cells.values():
            e, n, _ = site.frame.geodetic_to_enu(f.lonlat[:, 1], f.lonlat[:, 0], 0.0)
            self.assertLess(max(np.abs(e).max(), np.abs(n).max()), 3200.01)


class SilistraTest(unittest.TestCase):
    """GitHub #936: the bridge at Aydemir pitched at ~43 %; under 10 % with the solver and, since PR #993, without it."""

    def test_without_the_solver_the_deck_is_passable_too(self):
        # (it pitched at ~43 % without the solver until PR #993: a road meeting the deck at grade near its abutment no
        # longer raises an approach fill there, and the deck lies at 3.5 % without the solver as well)
        r = replay("silistra_936", interchange=False)
        self.assertFalse(r["interchange"])
        self.assertEqual(r["decks"], 1)
        self.assertLess(r["max_grade"], 0.1)

    def test_the_solver_levels_it(self):
        r = replay("silistra_936", interchange=True)
        self.assertTrue(r["interchange"])
        self.assertEqual(r["decks"], 1)
        self.assertLess(r["max_grade"], 0.1)
        self.assertLess(r["max_grade_jump"], 0.05)



class OverpassHeadroomTest(unittest.TestCase):
    """GitHub #960: the M1's overpass near Dundalk ends on the carriageways' 3 m fork stubs; the motorway under it now
    dips as under a single span (grading.UNDER_STUB_M): 3.3 m of road over road before, over 6 m now."""

    def test_the_m1_clears_its_overpass(self):
        r = replay("m1_ireland_960", interchange=False)
        self.assertGreater(r["min_gap"], 6.0)
        self.assertEqual(r["low"], [])



class JunctionGapTest(unittest.TestCase):
    """GitHub #915: at Tonkin Highway x Morley Drive a trunk road ends 1.7 m short of its junction; at 0.5 m it was
    left out of the underpass's dip and stood as 40-90 % steps where it met the lowered roads (grading.UNDER_NODE_M)."""

    def test_no_steps_round_the_interchange(self):
        r = replay("perth_915", interchange=False)
        self.assertLess(r["road_max_grade"], 0.25)
        self.assertEqual(r["low"], [])


class SelfOverpassTest(unittest.TestCase):
    """#148: Kawazu's Nanadaru loop, one road's helix at OSM layers 1, 2 and 3. Its level-2 turn was dropped as its
    level-3 turn's copy: the solve never saw it, its heights a line between its ends (19.5 %), 0.0-0.2 m from the turn
    over it for 100 m and more, the trucks on one turn in the other's deck."""

    def test_the_loops_turns_clear_each_other(self):
        r = replay("kawazu_nanadaru_148", interchange=False)
        self.assertGreater(r["min_self_gap"], interchanges.LOW_GAP_M)
        self.assertEqual(r["low"], [])


if __name__ == "__main__":
    unittest.main()
