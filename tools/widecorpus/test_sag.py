"""tq358 profile_sag_* (checks.lane_metrics): synthetic lane tracks on a flat terrain block, no build, no binaries."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np

from checks import SAG_VERSION, Terrain, lane_metrics, near_points, profile_runs, sag_dips_mm, sag_reference, surface
from compare import LANE_FIELDS, REVIEW_LIMIT, UNITS, pair, validate_metrics

SAG = ("profile_sag_over_10cm", "profile_sag_max_m", "profile_sag_samples")


def block(height):
    """A 420 m terrain block (origin -10, -10), every lattice column at height(x), asphalt."""
    terrain = Terrain.__new__(Terrain)
    terrain.origin = np.array([-10., -10.])
    x = np.arange(420) + terrain.origin[0]
    terrain.z = np.tile(np.asarray(height(x), dtype=float), (420, 1))
    terrain.mat = np.full((420, 420), surface.ASPHALT)
    return terrain


def dip_at(x0, depth=.3, half=5.):
    return lambda x: -depth*np.maximum(0., 1.-np.abs(x-x0)/half)


def soffit(x0, x1, z=6.):
    """A horizontal underside over the road (y -4..4) from x0 to x1: the samples under it are under a structure."""
    return [[[x0, -4, z], [x1, -4, z], [x1, 4, z]], [[x0, -4, z], [x1, 4, z], [x0, 4, z]]]


QUAD = np.array([[-1., -5.], [401., -5.], [401., 25.], [-1., 25.]])


def road(xy, level="ground", id="r"):
    return dict(id=id, level=level, width=3, lanes=1, paved=True, xy=xy)


class ProfileSag(unittest.TestCase):
    def test_sag_near_a_structure_is_counted(self):
        # stations 0..398 m; the sag's floor at 100 m (0.30, 0.18 at +-2 m, 0.06 at +-4 m); the soffit 119..131 m
        got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(dip_at(100)), [], soffit(119, 131), [])
        self.assertEqual(got["clearance_samples"], 6)                     # (120..130 under the soffit)
        self.assertEqual(got["profile_sag_over_10cm"], 3)
        self.assertAlmostEqual(got["profile_sag_max_m"], .3, places=4)
        self.assertEqual(got["profile_sag_samples"], 56)                  # (70..180 m: within 50 m, inclusive)

    def test_the_same_sag_far_from_any_structure_is_not_counted(self):
        got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(dip_at(100)), [], soffit(319, 331), [])
        self.assertEqual(got["profile_sag_over_10cm"], 0)
        self.assertEqual(got["profile_sag_max_m"], 0)
        self.assertEqual(got["profile_sag_samples"], 56)
        # no structure at all: nothing examined, the keys still there
        got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(dip_at(100)), [], [], [])
        self.assertEqual([got[k] for k in SAG], [0, 0, 0])

    def test_a_deck_on_another_way_counts_by_plan_distance(self):
        # the deck is its own OSM way 20 m to the side: along the ground track it is not there at all
        deck = [[[110, 17, 8], [140, 17, 8], [140, 23, 8]], [[110, 17, 8], [140, 23, 8], [110, 23, 8]]]
        lines = [road([[0, 0], [400, 0]]), road([[111, 20], [139, 20]], "bridge", "deck")]
        got = lane_metrics(lines, QUAD, block(dip_at(100)), deck, [], [])
        self.assertEqual(got["profile_sag_over_10cm"], 3)
        self.assertAlmostEqual(got["profile_sag_max_m"], .3, places=4)

    def test_smooth_grades_give_zero(self):
        for height in (lambda x: .05*x + (x-200)**2/10000,           # a 5000 m sag curve on a 5% grade
                       lambda x: (x-200)**2/10000,                     # its floor (median 16 m off: 0.0256 m)
                       lambda x: .04*x,                                # a constant grade
                       lambda x: -.06*x + 3):
            got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(height), [], soffit(189, 211, 60.), [])
            self.assertEqual(got["profile_sag_over_10cm"], 0)
            self.assertLess(got["profile_sag_max_m"], .03)
            self.assertGreater(got["profile_sag_samples"], 0)
        z = .04*np.arange(200)*2.
        np.testing.assert_array_equal(sag_reference(z), z)               # (exact: selection, no averaging)

    def test_a_track_shorter_than_the_window(self):
        # 15 samples (0..28 m): the floor at 14 m has 7 samples each side, its median 0
        lines = [road([[0, 0], [30, 0]])]
        got = lane_metrics(lines, QUAD, block(dip_at(14)), [], soffit(19, 25), [])
        self.assertEqual(got["lane_samples"], 15)
        self.assertEqual(got["profile_sag_over_10cm"], 3)
        self.assertEqual(got["profile_sag_samples"], 15)
        self.assertEqual(got, lane_metrics(lines, QUAD, block(dip_at(14)), [], soffit(19, 25), []))
        self.assertEqual(sag_reference([]).tolist(), [])
        self.assertEqual(sag_reference([5.]).tolist(), [5.])
        self.assertEqual(sag_reference([5., 1.]).tolist(), [5., 1.])     # (both ends: h = 0, dip 0)
        self.assertEqual(sag_reference([0., -1., 0., 0.]).tolist(), [0., 0., 0., 0.])

    def test_runs_split_at_gaps_and_holes(self):
        s = np.array([0., 2, 4, 8, 10, 12, 14, 16])
        z = np.array([0., 0, 0, 0, np.nan, 0, 0, 0])
        self.assertEqual([r.tolist() for r in profile_runs(s, z)], [[0, 1, 2], [3], [5, 6, 7]])
        self.assertEqual(profile_runs(np.zeros(0), np.zeros(0)), [])

    def test_near_points_is_exact_at_the_radius(self):
        pts = np.array([[0., 0], [50, 0], [50.001, 0], [-30, 40], [149, 0], [-100, -100]])
        got = near_points(pts, np.array([[0., 0], [199, 0]]), 50.)
        self.assertEqual(got.tolist(), [True, True, False, True, True, False])
        self.assertEqual(near_points(pts, np.zeros((0, 2)), 50.).tolist(), [False]*6)

    def test_repeat_runs_and_line_order_are_identical(self):
        lines = [road([[0, 0], [400, 0]]), road([[0, 2], [400, 2]], id="b"), road([[0, 0], [400, 0]], id="c")]
        args = (QUAD, block(dip_at(100)), [], soffit(119, 131), [])
        first = lane_metrics(lines, *args)
        self.assertEqual(first, lane_metrics(lines, *args))
        backwards = lane_metrics(lines[::-1], *args)
        self.assertEqual({k: first[k] for k in SAG}, {k: backwards[k] for k in SAG})
        self.assertEqual(first["profile_sag_over_10cm"], 9)

    def test_no_lanes_still_emits_the_keys(self):
        got = lane_metrics([], QUAD, block(lambda x: 0*x), [], [], [])
        self.assertEqual({k: got[k] for k in SAG}, dict.fromkeys(SAG, 0))
        self.assertTrue(all(k in got for k in SAG))


    def test_a_tunnel_floor_beside_a_bridge_is_not_scored(self):
        # a two-lane tunnel whose floor sags 30 cm at 100 m, a flat deck 20 m to the side: neither anchors the other
        x = np.arange(0., 401.)
        fz = -.3*np.maximum(0., 1.-np.abs(x-100)/5.)
        floor = [t for i in range(400) for t in ([[x[i], -6, fz[i]], [x[i+1], -6, fz[i+1]], [x[i+1], 6, fz[i+1]]],
                                                [[x[i], -6, fz[i]], [x[i+1], 6, fz[i+1]], [x[i], 6, fz[i]]])]
        deck = [[[80, 17, 8], [120, 17, 8], [120, 23, 8]], [[80, 17, 8], [120, 23, 8], [80, 23, 8]]]
        tunnel = dict(road([[0, 0], [400, 0]], "tunnel", "t"), width=6, lanes=2)
        lines = [tunnel, road([[81, 20], [119, 20]], "bridge", "deck")]
        got = lane_metrics(lines, QUAD, block(lambda x: 0*x+20), deck, [], floor)
        self.assertEqual(got["drive_hole_samples"], 0)                    # (the tunnel lanes are on its floor)
        self.assertEqual(got["profile_sag_over_10cm"], 0)
        self.assertEqual(got["profile_sag_max_m"], 0)
        self.assertEqual(got["profile_sag_samples"], 19)                  # (the deck's own 82..118 m only)
        # the same sag on a ground road beside the same deck is counted: the fixture does reach the scorer
        ground = dict(tunnel, level="ground")
        got = lane_metrics([ground, lines[1]], QUAD, block(dip_at(100)), deck, [], [])
        self.assertEqual(got["profile_sag_over_10cm"], 6)

    def test_the_threshold_does_not_move_with_the_datum(self):
        for depth, want in ((.10, 0), (.101, 1)):
            got = [lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(lambda x: datum + dip_at(100, depth)(x)), [],
                                soffit(119, 131, datum + 6), []) for datum in (0., 32., -432.1)]
            self.assertEqual([g["profile_sag_over_10cm"] for g in got], [want]*3)
            self.assertEqual({g["profile_sag_max_m"] for g in got}, {depth})
        # a 100 mm dip whose heights sit on half millimetres (-8.1595 / -8.2595 m), then 1 mm and 32 m higher
        for shift in (0., .001, 32., -.0005):
            z = np.full(31, -8.1595+shift)
            z[15] = -8.2595+shift
            self.assertEqual(sag_dips_mm(z)[15], 100)

    def test_the_window_is_31_samples(self):
        # trenches at -0.30 m: 15 samples (86..114 m) are fewer than half of a 31-sample window wherever it sits,
        # so all 15 count (a window of 29 or fewer: none at the middle); 16 samples (86..116 m) are more than half of
        # every window centred in them, so none count (a window of 33 or more: all 16)
        for width, want in ((14.5, 15), (15.5, 0)):
            trench = lambda x: np.where(np.abs(x-(86+width-.5)) <= width, -.3, 0.)
            got = lane_metrics([road([[0, 0], [400, 0]])], QUAD, block(trench), [], soffit(119, 131), [])
            self.assertEqual(got["profile_sag_over_10cm"], want)

    def test_a_mapped_bridge_without_a_deck_is_no_structure(self):
        # the bridge way is mapped but nothing was built under it: its samples are holes, not anchors
        lines = [road([[0, 0], [400, 0]]), road([[111, 20], [139, 20]], "bridge", "deck")]
        got = lane_metrics(lines, QUAD, block(dip_at(100)), [], [], [])
        self.assertEqual(got["drive_hole_samples"], 14)
        self.assertEqual([got[k] for k in SAG], [0, 0, 0])


class SagCompare(unittest.TestCase):
    def test_compare_wiring(self):
        self.assertEqual((UNITS["profile_sag_over_10cm"], REVIEW_LIMIT["profile_sag_over_10cm"]), (5, 5))
        self.assertTrue(set(SAG) <= LANE_FIELDS)

        def scene(count, peak, examined):
            m = {"lane_samples": 10, "profile_sag_over_10cm": count, "profile_sag_max_m": peak,
                 "profile_sag_samples": examined}
            return dict(snapshot="s", code="c", tiles={"A": dict(metrics=m, seconds=1),
                                                       "B": dict(metrics={**m, "profile_sag_over_10cm": 0, "profile_sag_max_m": .05},
                                                                 seconds=1)})
        got = pair({"id": "p"}, scene(0, .02, 40), scene(5, .31, 30))
        self.assertIn(["A", "profile_sag_over_10cm"], got["alerts"])
        self.assertNotIn(["A", "profile_sag_samples"], got["alerts"])
        self.assertEqual(got["regression"], 1.0)                          # (5 samples / weight 5; lower is better)
        self.assertEqual(got["delta"]["profile_sag_max_m"], .26)          # (a max over tiles, not a sum)
        fixed = pair({"id": "p"}, scene(4, .2, 40), scene(0, .02, 40))
        self.assertLess(fixed["score_candidate"], fixed["score_default"])
        # rules never mix: one side measured by round 1 (no version), the other by these rules
        current = scene(0, .02, 40)
        current["tiles"]["A"]["metrics"]["profile_sag_version"] = SAG_VERSION
        with self.assertRaisesRegex(ValueError, "profile sag versions"):
            pair({"id": "p"}, current, scene(5, .31, 30))
        self.assertNotIn("profile_sag_version", got["delta"])
        legacy = {"tiles": {"A": {"metrics": {**dict.fromkeys(LANE_FIELDS - set(SAG), 0), "lane_samples": 1,
                                              "marking_fragments": 0, "source_faults": 0, "lidar_waits": 0}}}}
        with self.assertRaisesRegex(ValueError, "profile_sag_over_10cm"):
            validate_metrics(legacy, "default")
        # the degradation report: the sag count is a defect, its coverage and its max are not
        import degrade_report
        summary = degrade_report.defect_summary([got])
        self.assertEqual(summary["worse"], {"profile_sag_over_10cm": 5})
        self.assertEqual(summary["better"], {})                           # (profile_sag_samples fell 80 -> 60)

    def test_a_resumed_run_never_mixes_sag_rules(self):
        import degrade_report
        import degrade_run
        lanes = {**dict.fromkeys(LANE_FIELDS | {"marking_fragments", "source_faults", "lidar_waits"}, 0),
                 "lane_samples": 4, "profile_sag_version": SAG_VERSION}
        round1 = {k: v for k, v in lanes.items() if k != "profile_sag_version"}
        pre = {k: v for k, v in round1.items() if k not in SAG}
        identity = degrade_run.digest([{"id": "p"}, 30, "c", degrade_run.degrade.env("D0")])
        row = lambda m: dict(id="p", identity=identity, snapshot="t", code="c", tiles={"A": dict(metrics=m, seconds=1)})
        # (in the worktree, not the system temporary folder: a read-only sandbox can still run it)
        with tempfile.TemporaryDirectory(prefix=".test_sag-", dir=Path(__file__).resolve().parent) as d:
            out = Path(d)
            (out / "D0").mkdir()
            # build_step: a record of other rules (before the class, round 1) is measured again from the kept tiles
            for old in (pre, round1):
                (out / "D0.json").write_text(json.dumps(row(old)))
                with mock.patch("checks.measure", return_value={"A": dict(metrics=lanes, seconds=1)}) as measure:
                    got = degrade_run.build_step({"id": "p"}, out, "D0", 30, out, "c", "t")
                measure.assert_called_once()
                self.assertEqual(got["tiles"]["A"]["metrics"], lanes)
                self.assertEqual(json.loads((out / "D0.json").read_text())["tiles"]["A"]["metrics"], lanes)
            # a current record is reused as it is
            with mock.patch("checks.measure") as measure:
                degrade_run.build_step({"id": "p"}, out, "D0", 30, out, "c", "t")
            measure.assert_not_called()
            # compare_step: a record of other rules on either side is refused before pair()
            (out / "D1.json").write_text(json.dumps(row(lanes)))
            with mock.patch("degrade_metrics.Build"), mock.patch("degrade_metrics.place_rows"), \
                    mock.patch("degrade_metrics.save_rows"), mock.patch("degrade_metrics.building_rows", return_value={}):
                for old, error in ((pre, "D0 A missing measurements: profile_sag_max_m"),
                                   (round1, "D0 A profile sag version None, not")):
                    (out / "D0.json").write_text(json.dumps(row(old)))
                    with self.assertRaisesRegex(ValueError, error):
                        degrade_run.compare_step({"id": "p"}, out, "D1", None)
                    self.assertFalse((out / "cmp_D1.json").exists())
                (out / "D0.json").write_text(json.dumps(row(lanes)))
                degrade_run.compare_step({"id": "p"}, out, "D1", None)
            # the report: a saved comparison of these rules is read, an older one (or none) holds the place out
            self.assertTrue(degrade_report.current_comparison(out / "cmp_D1.json"))
            stale = json.loads((out / "cmp_D1.json").read_text())
            del stale["profile_sag_version"]
            (out / "cmp_D2.json").write_text(json.dumps(stale))
            self.assertFalse(degrade_report.current_comparison(out / "cmp_D2.json"))
            self.assertFalse(degrade_report.current_comparison(out / "cmp_D3.json"))


if __name__ == "__main__":
    unittest.main()
