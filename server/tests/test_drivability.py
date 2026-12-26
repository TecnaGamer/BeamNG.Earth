"""The roads round reported places (tests/drivability.py) are never less drivable than the baseline, and an improvement
is written to the baseline (python server/tests/drivability.py --update) so that it holds from then on."""
from concurrent.futures import TimeoutError as FutureTimeoutError
import sys
import time
import unittest
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import drivability as dv  # noqa: E402

UPDATE = "python server/tests/drivability.py --update {}"

# The baseline was 20 merged PRs behind the code at 2026-11-18 (402b4d85d, PR 19, was its last). Re-measured on the head and bisected
# per site, the sites that were worse were not all new defects (a site's score, 402b4d85d's baseline -> the head's):
#   a20_921 10.7 -> 18.3: the measurement. The native gradebins' under_deck rule (53edbea74) grades the ground past an abutment's
#       end under the deck at the abutment's slope; the harness walks that ground as a road under its own deck, 13 m of it.
#   perth_915 44.9 -> 63.0: PR 19 (find-ground), but not the track's ramp, which is at railways.GRADE with no step
#       (test_findground RiseRampTest). Measured chain (2026-11-18): two rail bridges and two motorway decks cross one street
#       (Morley Drive) side by side, the rails 4.8 m from the southbound deck's axis. The street under the decks is dug 6 m by
#       the road decks' own dip (grading._lower_underpasses, still the older law for a road deck: the road goes down) while the
#       rail bridges, by find-ground, leave the street where the elevation has it and rise 5.25 m over THAT ground (railways
#       are the elevation's alone: their beds are pure in it, railprofile.py), so the rail stands 11.7 m over the dug street
#       and its 5 % approaches are 5 m embankments whose toes lie under both ends of the motorway deck: the ground there
#       27.5-28.1 over the deck's 26.8-27.2, and the deck, which stays DECK_CLEAR over the ground under it with its
#       abutments pinned, rises 1.2 m in its first 3.4 m (a 35 % grade) and drops 0.8 m at its end. Without the rise
#       (plain_underpasses -> []) 45.6, steps 136 -> 40; RISE_PIECE_M 25 -> 60 changes nothing (62.9). BNE_SHAPES=1, where no
#       road is dug and the decks rise instead (the one rule), 44.8 with the rise and 49.2 without it. Making the legacy dips
#       follow find-ground for road decks too (findground.leaves in _lower_underpasses, every span) measured 63.0 -> 30.6 here
#       and 1126.7 -> 1076.0 over the 29 sites (castlegar 21.8 -> 5.7, prague 34.1 -> 29.9, m1_ireland 71.0 -> 68.6;
#       mooslacken 11.2 -> 16.3 the one worse): that is the I-20 question (a motorway over a local road: dug or raised), not
#       the rail's. A defect, not fixed (the baseline holds it).
#   casagranda_portal 35.0 -> 55.3, casagranda_bridge 37.4 -> 51.1: PR 34 (tunnel mouths: a tunnel's portal where a bridge
#       goes on read the ground line outward from the mouth, the gorge's floor 14 m under the deck: the tunnels and the
#       bridge between them lowered 15 m, 31 % grade into the portal). Fixed: where a bridge goes on the portal is the
#       structure's own height (roads.mouth_over_deck), 30.9 and 26.7, under both the old numbers (the bridge between the
#       tunnels no longer climbs 5 m in its 31 m).
#   riva_pontera_tunnel 20.6 -> 24.2 (the centre line of d4d83607 rises 1.8 m), boston_storrow_massave 26.1 -> 31.3,
#       boston_bowker 81.6 -> 84.3, paris_maillot_ax 120.0 -> 124.5, tamar_bridge 20.7 -> 21.4: PR 33 (retaining walls: the wall
#       line between two roads at other levels, which the harness reads as a step across it). The Riva one is a probable
#       defect; not fixed (the baseline holds them).
#   vienna_mooslacken 8.0 -> 11.2 (steps 75 -> 34): PR 39 (rail grade 5 %, the rail beds' ramps), fewer longer steps.
# Fix the defect, then lock the improvement in with UPDATE.


compare = dv.compare


def drivability_failures(measured, baseline, sites=dv.SITES):
    """Every site's failure against the baseline, for all sites measured: an error or timeout, a missing baseline,
    worse, or improved. measured: [(name, result, error)]. One line per bad site, with its value against the baseline;
    empty when every site is as the baseline has it."""
    failures = []
    for name, result, error in measured:
        if error is not None:
            failures.append(f"{name} failed ({sites[name][1]}): {error}")
            continue
        if name not in baseline:
            failures.append(f"{name} has no baseline: {UPDATE.format(name)}")
            continue
        worse, better = compare(result, baseline[name])
        scores = f"score {dv.score(baseline[name]):.1f} -> {dv.score(result):.1f}"
        if worse:
            failures.append(f"{name} got worse ({sites[name][1]}), {scores}:\n  " + "\n  ".join(worse))
        if better:
            failures.append(f"{name} improved, {scores}: lock it in with {UPDATE.format(name)}\n  "
                            + "\n  ".join(better))
    return failures


def independence_failures(runs, pinned):
    """Every case that failed or differs from its site's pinned measurement. runs: [(name, variant, result, error)];
    pinned: {name: (result, error)}. One line per bad site and variant, with its value against the pinned one."""
    failures = []
    for name, variant, result, error in runs:
        want, pinned_error = pinned[name]
        if error is not None:
            failures.append(f"{name} {variant} failed: {error}")
        elif pinned_error is not None:
            failures.append(f"{name} {variant}: pinned measurement failed: {pinned_error}")
        elif result != want:
            failures.append(f"{name} {variant}: {result!r} != pinned {want!r}")
    return failures


def future_result(future, deadline, budget):
    """A future's (result, error) by the deadline: a timeout or other error becomes an error line, not an exception."""
    try:
        return future.result(timeout=max(0.0, deadline - time.monotonic())), None
    except FutureTimeoutError:
        return None, f"timed out: still measuring after {budget:g} s"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def stop_pool(pool):
    """Kill a pool's running workers and shut it down without waiting for a hung site."""
    for proc in list((getattr(pool, "_processes", None) or {}).values()):
        proc.kill()
    pool.shutdown(wait=False, cancel_futures=True)


@pytest.mark.heavy_run         # (sites built in worker processes: the heavy-run lock, #455)
class DrivabilityTest(unittest.TestCase):
    """On every platform: Windows built other roads at 2 of the sites until the maths was made deterministic (GitHub
    #1169: dm.rs / dnp.py / dmath.py, tests/test_determinism.py); the 27 sites now measure the same on Linux (glibc 2.35
    and 2.44) and Windows."""

    TIMEOUT_S = 165        # (a little under the test's 180 s limit: a hung site is listed)

    def test_no_site_gets_worse(self):
        baseline = dv.load_baseline()
        order = {name: i for i, name in enumerate(dv.SITES)}
        measured = sorted(dv.measure_guarded(dv.SITES, timeout=self.TIMEOUT_S), key=lambda row: order[row[0]])
        failures = drivability_failures(measured, baseline)
        self.assertFalse(failures, "\n".join(failures))


@pytest.mark.heavy_run         # (sites built in worker processes: the heavy-run lock, #455)
class IndependenceTest(unittest.TestCase):
    """The roads must not depend on how many cells are planned at once or on where a session started: in the game the
    planner runs PLAN_THREADS cells at once, and the player arrives from anywhere.

    Cells planned at the same time once shared state: on main (1.9.1-beta) Silistra's bridge got a 1.9 m step in 25 %
    of the runs with 4 threads and 42 % with all 11 of its cells at once, never with one thread and in any order one
    at a time. A race shows only in some runs, so Silistra plans all its cells at once RACE_RUNS times: a race that
    common passes all of them in about 1 % of the test runs."""
    SITES = ("silistra_936", "vienna_s1_breitenleer_1083", "perth_915", "compiegne_roundabout")
    VARIANTS = ({"threads": 16}, {"approach": (0.0, 600.0)}, {"approach": (600.0, 0.0)})
    RACE_SITE, RACE_RUNS = "silistra_936", 8
    TIMEOUT_S = 105        # (a little under the test's 120 s limit: a hung run is listed)

    def test_threads_and_approach_change_nothing(self):
        cases = [(name, v) for name in self.SITES for v in self.VARIANTS]
        cases += [(self.RACE_SITE, {"threads": 16})] * (self.RACE_RUNS - 1)
        deadline = time.monotonic() + self.TIMEOUT_S
        with dv.site_pool("test_drivability: threads and approach") as pool:
            pinned = {name: pool.submit(dv.measure, name) for name in self.SITES}
            runs = [(name, v, pool.submit(dv.measure, name, **v)) for name, v in cases]
            pinned_results = {name: future_result(run, deadline, self.TIMEOUT_S) for name, run in pinned.items()}
            results = [(name, variant, *future_result(run, deadline, self.TIMEOUT_S))
                       for name, variant, run in runs]
            if any(error and error.startswith("timed out") for _, error in pinned_results.values()) or \
                    any(error and error.startswith("timed out") for _, _, _, error in results):
                stop_pool(pool)
        failures = independence_failures(results, pinned_results)
        self.assertFalse(failures, "\n".join(failures))


@pytest.mark.heavy_run         # (sites built in worker processes: the heavy-run lock, #455)
class PlansFormatTest(unittest.TestCase):
    """The roads must not depend on the plans' format number, which only says which plans are the code's (it is in every
    interchange's key, a hash). A61 near Marignane, where three interchanges give the same two roads' pieces, got 326
    steps at format 95 and 357 at 97 (a motorway's step_m 5.9 m and 21.5 m): the pieces were put together in the keys'
    order, and where two tie the first wins. test_ix_pipeline holds the order on its own, in a second."""
    SITE = "a61_928"
    FORMATS = (95, 96, 97)

    def test_the_numbers_change_nothing(self):
        import grading
        self.assertTrue(grading.SHAPES_ON, "the interchange solver (BNE_SHAPES=1) is what the format number reached")
        with dv.site_pool("test_drivability: plans formats") as pool:
            runs = [pool.submit(dv.measure, self.SITE, plans_format=n) for n in self.FORMATS]
            results = [run.result() for run in runs]
        for n, result in zip(self.FORMATS[1:], results[1:]):
            with self.subTest(plans_format=n):
                self.assertEqual(result["tracks"], results[0]["tracks"])
                self.assertEqual(result, results[0])


class BaselineCommitTest(unittest.TestCase):
    def test_the_baseline_is_not_written_without_the_commit_it_was_measured_on(self):
        # (#477: git not on PATH, _head() None, and --update wrote "_measured_on": null)
        before = dv.BASELINE.read_bytes()
        with self.assertRaises(ValueError):
            dv.write_baseline([], None)
        self.assertEqual(dv.BASELINE.read_bytes(), before)

    def test_the_commit_is_read_from_the_files_of_a_worktree_and_of_a_checkout(self):
        # (#481: no git binary; a worktree's .git file names its gitdir, whose commondir holds the refs, loose or packed)
        import tempfile
        a, b = "1" * 40, "2" * 40
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            common = tmp / "repo" / ".git"
            gitdir = common / "worktrees" / "w"
            gitdir.mkdir(parents=True)
            (gitdir / "commondir").write_text("../..\n")
            (gitdir / "HEAD").write_text("ref: refs/heads/topic\n")
            (common / "packed-refs").write_text("# pack-refs with: peeled\n%s refs/heads/topic\n^%s\n" % (a, b))
            tree = tmp / "w"
            tree.mkdir()
            (tree / ".git").write_text("gitdir: %s\n" % gitdir.as_posix())
            self.assertEqual(dv._commit(tree), a[:12])              # (packed)
            (common / "refs" / "heads").mkdir(parents=True)
            (common / "refs" / "heads" / "topic").write_text(b + "\n")
            self.assertEqual(dv._commit(tree), b[:12])              # (loose, before packed)
            (gitdir / "HEAD").write_text(a + "\n")
            self.assertEqual(dv._commit(tree), a[:12])              # (detached)
            (common / "HEAD").write_text("ref: refs/heads/topic\n")
            self.assertEqual(dv._commit(tmp / "repo"), b[:12])      # (a checkout's own .git directory)
            self.assertIsNone(dv._commit(tmp))                      # (no repository)


class ScoreTest(unittest.TestCase):
    def test_a_point_per_doubling_over_the_limit(self):
        entry = {"parts": {"ground:a": {"step_m": 0.4, "grade": 0.15}, "bridge:b": {"lift_g": 0.4, "step_m": 0.05}}}
        self.assertAlmostEqual(dv.score(entry), 3.0)

    def test_drivable_is_zero(self):
        self.assertEqual(dv.score({"parts": {}}), 0)


class TrackTest(unittest.TestCase):
    def test_empty_invalid_and_subthreshold_tracks(self):
        xy = np.column_stack((np.arange(4), np.zeros(4)))
        inside = np.ones(4, dtype=bool)
        where = {"surface": "road", "part": "r", "class": "residential"}
        def sample(z):
            report = dv.Report()
            report.add(where, xy, np.asarray(z), inside, centre=True)
            return report.result()
        with self.assertRaises(ValueError):
            dv.Report().result()
        with self.assertRaises(ValueError):
            sample([0., 0., np.nan, 0.])
        a, b = sample([0., 0., 0., 0.]), sample([0., 1e-12, 0., 0.])
        self.assertEqual(a["parts"], b["parts"])
        self.assertNotEqual(a["tracks"], b["tracks"])


class CompareTest(unittest.TestCase):
    base = {"steps": 10, "parts": {"ground:a": {"step_m": 1.0, "grade": 0.0}}}

    def result(self, steps=10, **parts):
        return {"steps": steps, "parts": {k: {"class": "primary", "step_m_at": [0, 0], **v} for k, v in parts.items()}}

    def test_same_passes(self):
        self.assertEqual(compare(self.result(**{"ground:a": {"step_m": 1.01}}), self.base), ([], []))

    def test_a_worse_part_and_a_new_bad_part_fail(self):
        worse, _ = compare(self.result(**{"ground:a": {"step_m": 1.2}, "bridge:b": {"step_m": 0.5}}), self.base)
        self.assertEqual(len(worse), 2)

    def test_a_bad_part_may_shift_within_the_relative_tolerance(self):
        self.assertEqual(compare(self.result(steps=10, **{"ground:a": {"step_m": 1.04}}), self.base), ([], []))
        self.assertEqual(len(compare(self.result(**{"ground:a": {"step_m": 1.06}}), self.base)[0]), 1)
        self.assertEqual(len(compare(self.result(**{"ground:a": {"step_m": 0.94}}), self.base)[1]), 1)

    def test_a_new_bad_part_gets_only_the_absolute_tolerance(self):
        worse, _ = compare(self.result(**{"ground:a": {"step_m": 1.0}, "bridge:b": {"step_m": 0.13}}), self.base)
        self.assertEqual(len(worse), 1)

    def test_a_fixed_part_must_be_locked_in(self):
        worse, better = compare(self.result(steps=0), self.base)
        self.assertEqual(worse, [])
        self.assertEqual(len(better), 2)


class DrivabilityFailuresTest(unittest.TestCase):
    """The test reports every bad site at once, not only the first: pytest's unittest runner stops at the first failed
    subTest (compiegne_roundabout, 7th of 33, hid the other 26)."""

    SITES = {name: ("drive", name) for name in ("first", "middle", "last")}
    BASELINE = {"first": {"steps": 0, "parts": {}},
                "middle": {"steps": 0, "parts": {}},
                "last": {"steps": 10, "parts": {}}}

    @staticmethod
    def result(steps=0, **parts):
        return {"steps": steps, "parts": {k: {"class": "primary", "step_m_at": [0, 0], **v} for k, v in parts.items()}}

    def test_raise_timeout_and_worse_sites_are_all_listed(self):
        measured = [
            ("first", None, "RuntimeError: boom"),
            ("middle", None, "timed out: still measuring after 165 s"),
            ("last", self.result(steps=3), None),
        ]
        baseline = {**self.BASELINE, "last": {"steps": 0, "parts": {}}}
        failures = drivability_failures(measured, baseline, self.SITES)
        self.assertEqual(len(failures), 3, failures)
        for name, line in zip(("first", "middle", "last"), failures):
            self.assertTrue(line.startswith(name), line)
        self.assertIn("RuntimeError: boom", failures[0])
        self.assertIn("timed out: still measuring after 165 s", failures[1])
        self.assertIn("steps 0 -> 3", failures[2])

    def test_bad_sites_at_the_start_middle_and_end_are_all_listed(self):
        measured = [
            ("first", self.result(steps=3), None),
            ("middle", self.result(**{"ground:a": {"step_m": 0.5}}), None),
            ("last", self.result(steps=0), None),
        ]
        failures = drivability_failures(measured, self.BASELINE, self.SITES)
        self.assertEqual(len(failures), 3, failures)
        for name, line in zip(("first", "middle", "last"), failures):
            self.assertTrue(line.startswith(name), line)
        self.assertIn("steps 0 -> 3", failures[0])
        self.assertIn("step_m ok -> 0.5", failures[1])
        self.assertIn("steps 10 -> 0", failures[2])

    def test_no_bad_site_passes(self):
        measured = [("first", self.result(), None), ("middle", self.result(), None),
                    ("last", self.result(steps=10), None)]
        self.assertEqual(drivability_failures(measured, self.BASELINE, self.SITES), [])


class FakeFuture:
    def __init__(self, value=None, error=None):
        self.value, self.error = value, error

    def result(self, timeout=None):
        if self.error is not None:
            raise self.error
        return self.value


class IndependenceFailuresTest(unittest.TestCase):
    def test_raise_timeout_and_differing_variants_are_all_listed(self):
        pinned = {name: ({"site": name, "steps": 0, "parts": {}, "tracks": "a"}, None)
                  for name in ("first", "middle", "last")}
        runs = [
            ("first", {"threads": 16}, None, "RuntimeError: boom"),
            ("middle", {"approach": (0.0, 600.0)}, None, "timed out: still measuring after 105 s"),
            ("last", {"approach": (600.0, 0.0)}, {**pinned["last"][0], "parts": {"ground:a": {"step_m": 0.2}}}, None),
        ]
        failures = independence_failures(runs, pinned)
        self.assertEqual(len(failures), 3, failures)
        for name, line in zip(("first", "middle", "last"), failures):
            self.assertTrue(line.startswith(name), line)
        self.assertIn("RuntimeError: boom", failures[0])
        self.assertIn("timed out: still measuring after 105 s", failures[1])
        self.assertIn("ground:a", failures[2])

    def test_a_hung_future_becomes_a_timeout_line(self):
        result, error = future_result(FakeFuture(error=FutureTimeoutError()), time.monotonic() + 100, 105)
        self.assertIsNone(result)
        self.assertEqual(error, "timed out: still measuring after 105 s")

    def test_a_future_that_finishes_gives_its_result(self):
        result, error = future_result(FakeFuture(value={"steps": 0}), time.monotonic() + 100, 105)
        self.assertEqual((result, error), ({"steps": 0}, None))

    def test_matching_variants_pass(self):
        pinned = {"first": ({"site": "first", "steps": 0, "parts": {}, "tracks": "a"}, None)}
        self.assertEqual(independence_failures(
            [("first", {"threads": 16}, dict(pinned["first"][0]), None)], pinned), [])


class LeadTest(unittest.TestCase):
    """#188: a deck kept as two parts of its road, each carried on past the other, is measured on along the other."""

    @staticmethod
    def deck(fid, x0, x1):
        from types import SimpleNamespace
        x = np.arange(x0, x1 + 0.5, 1.0)
        return SimpleNamespace(surface="bridge", fid=fid, spec=None, xy=np.c_[x, np.zeros(len(x))],
                               z=np.full(len(x), 10.0))

    def test_an_overlapping_part_of_the_same_road_goes_on(self):
        a, b = self.deck("road1", 0.0, 40.0), self.deck("road1", 25.0, 70.0)     # (15 m over each other)
        xy, z = dv._lead(a, False, [a, b], lambda q: np.full(len(q), 2.0), {}, {})
        self.assertTrue((z == 10.0).all(), z)
        self.assertGreater(float(xy[0, 0]), 40.0)

    def test_another_road_joined_in_its_middle_goes_on_along_it(self):
        # (#468, Casagranda: an 11 m gallery joined by a map node to the middle of the Galleria Casagranda tube: its lead
        # fell back to the hill 20 m over the floor)
        from types import SimpleNamespace
        y = np.arange(-30.0, 30.5, 1.0)
        tube = SimpleNamespace(surface="tunnel", fid="big.0", spec=None, xy=np.c_[np.zeros(len(y)), y],
                               z=np.full(len(y), 10.0))
        u = np.arange(0.0, 11.5, 1.0)        # (off it at an angle, as the gallery leaves the tube: (1, -0.19))
        gallery = SimpleNamespace(surface="tunnel", fid="gal.0", spec=None, xy=np.c_[u, -0.19 * u],
                                  z=np.full(len(u), 10.0))
        nodes = {"big": [(7, 0.0, 0.0)], "gal": [(7, 0.0, 0.0)]}
        lines = {"big": tube.xy, "gal": gallery.xy}
        xy, z = dv._lead(gallery, True, [gallery, tube], lambda q: np.full(len(q), 30.0), nodes, lines)
        self.assertTrue((z == 10.0).all(), z)
        self.assertEqual(len(z), dv.LEAD_M)
        self.assertTrue(np.allclose(xy[:, 0], 0.0) and (xy[:, 1] > 0.0).all())     # (on along the tube, ahead)

    def test_another_roads_overlapping_deck_does_not(self):
        a, b = self.deck("road1", 0.0, 40.0), self.deck("road2", 25.0, 70.0)
        _xy, z = dv._lead(a, False, [a, b], lambda q: np.full(len(q), 2.0), {}, {})
        self.assertTrue((z == 2.0).all(), z)

    def test_no_lead_past_an_end_where_no_road_continues(self):
        # (#481: past the Galleria Adige-Garda's mapped end in the mountain, the lead measured the mountain's surface)
        a = self.deck("road1", 0.0, 40.0)
        ground = lambda q: np.full(len(q), 2.0)     # noqa: E731
        xy, z = dv._lead(a, False, [a], ground, {"road1": [(1, 0.0, 0.0), (2, 40.0, 0.0)]}, {})
        self.assertEqual(len(xy), 0)
        self.assertEqual(len(z), 0)
        # (another road holding the node there: the road goes on, on the ground)
        _xy, z = dv._lead(a, False, [a], ground, {"road1": [(1, 0.0, 0.0), (2, 40.0, 0.0)], "road2": [(2, 40.0, 0.0)]}, {})
        self.assertEqual(len(z), dv.LEAD_M)
        # (no node of its own at the end: the road runs on past its structure, on the ground)
        _xy, z = dv._lead(a, False, [a], ground, {"road1": [(1, 0.0, 0.0), (2, 90.0, 0.0)]}, {})
        self.assertEqual(len(z), dv.LEAD_M)
        # (a short structure: its other end's node, a junction, lies within reach too; the end's own node decides)
        short = self.deck("road1", 0.0, 9.0)
        xy, z = dv._lead(short, False, [short], ground, {"road1": [(1, 0.0, 0.0), (2, 9.0, 0.0)], "road2": [(1, 0.0, 0.0)]}, {})
        self.assertEqual(len(z), 0)

    def test_the_lead_on_the_ground_follows_its_road_round_a_bend(self):
        # (Porte Maillot: straight on, the lead left the road and measured the bank beside it as a step)
        a = self.deck("road1", 0.0, 40.0)
        bank = lambda q: np.where((q[:, 0] > 43.5) & (q[:, 1] < 1.0), 7.0, 10.0)     # noqa: E731
        line = np.array([[-20.0, 0.0], [43.0, 0.0], [43.0, 30.0]])
        for way in (line, line[::-1]):                  # (mapped either way)
            xy, z = dv._lead(a, False, [a], bank, {}, {"road1": way})
            self.assertTrue(np.allclose(xy[2], [43.0, 0.0]) and np.allclose(xy[-1], [43.0, 7.0]), xy)
            self.assertTrue((z == 10.0).all(), z)
        # (a bank across the road itself is still measured)
        _xy, z = dv._lead(a, False, [a], lambda q: np.where(q[:, 1] > 3.0, 7.0, 10.0), {}, {"road1": line})
        self.assertEqual(float(z[-1]), 7.0)
        # (the map's line ends 4 m on: straight on from there; before the deck's end: straight on from the deck)
        xy, _z = dv._lead(a, False, [a], bank, {}, {"road1": np.array([[0.0, 0.0], [44.0, 0.0]])})
        self.assertTrue(np.allclose(xy[:, 0], np.arange(41.0, 51.0)), xy)
        xy, _z = dv._lead(a, False, [a], bank, {}, {"road1": np.array([[0.0, 0.0], [37.0, 0.0]])})
        self.assertTrue(np.allclose(xy[:, 0], np.arange(41.0, 51.0)), xy)

    @staticmethod
    def road(fid, turn, z=10.0, gap=0.0, length=40.0):
        """A deck of road fid leaving (40, 0) at `turn` degrees off straight on, its first point gap m along it."""
        from types import SimpleNamespace
        s = np.arange(gap, length + 0.5, 1.0)
        t = np.radians(turn)
        return SimpleNamespace(surface="bridge", fid=fid, spec=None, xy=np.c_[40.0 + s * np.cos(t), s * np.sin(t)],
                               z=np.full(len(s), z))

    def lead_at(self, structures, lines):
        """The lead past the end of road1's 40 m deck, at a map node all of `lines` hold; the ground at 2 m."""
        a = self.deck("road1", 0.0, 40.0)
        nodes = {f: [(7, 40.0, 0.0)] for f in ("road1", *lines)}
        return dv._lead(a, False, [a, *structures], lambda q: np.full(len(q), 2.0), nodes, {"road1": a.xy, **lines})

    def test_at_a_fork_the_straightest_road_goes_on_not_the_nearest(self):
        # (#967, Breitenleer Strasse: the ramp joining at 115 degrees lay 0.2 m from the deck's end, the street's own next
        # deck 0.4 m; mapped either way)
        ramp, street = self.road("ramp", 115.0, z=7.0), self.road("street", 0.0, gap=0.4)
        for line in (street.xy, street.xy[::-1]):
            for both in ([ramp, street], [street, ramp]):
                xy, z = self.lead_at(both, {"ramp": ramp.xy, "street": line})
                self.assertTrue((z == 10.0).all() and len(z) == dv.LEAD_M, (xy, z))
                self.assertTrue(np.allclose(xy[:, 1], 0.0), xy)

    def test_a_road_on_the_ground_goes_on_before_a_forks_other_deck(self):
        # (#967, the M1 and Porte Maillot: read back along the fork's other branch at 145 and 171 degrees)
        branch = self.road("branch", 165.0, z=7.0)
        on = self.road("on", 10.0).xy
        xy, z = self.lead_at([branch], {"branch": branch.xy, "on": on})
        self.assertTrue((z == 2.0).all() and len(z) == dv.LEAD_M, z)
        self.assertTrue(np.allclose(xy, on[1:dv.LEAD_M + 1]), xy)       # (on the road's line, not straight on)

    def test_a_sharp_corner_leaves_no_road_out(self):
        # (#967: the points of the joined deck that lay behind the end were dropped, 33 m of road before it curved round)
        for turn in (70.0, 110.0):
            t = np.radians(turn)
            leg = np.array([40.0, 0.0]) + np.arange(0.0, 31.0)[:, None] * [np.cos(t), np.sin(t)]
            corner = self.road("other", turn)
            corner.xy = np.concatenate([leg, leg[-1] + np.arange(1.0, 61.0)[:, None] * [1.0, 0.0]])    # (curving ahead again)
            corner.z = 10.0 - 0.1 * np.arange(len(corner.xy))
            xy, z = self.lead_at([corner], {"other": corner.xy})
            self.assertTrue(np.allclose(xy, corner.xy[1:dv.LEAD_M + 1]), (turn, xy))
            self.assertTrue(np.allclose(z, corner.z[1:dv.LEAD_M + 1]), (turn, z))

    def test_its_own_road_goes_on_before_a_straighter_one(self):
        xy, z = dv._lead(self.deck("road1", 0.0, 40.0), False, [], lambda q: np.full(len(q), 2.0),
                         {"road1": [(7, 40.0, 0.0)], "road2": [(7, 40.0, 0.0)]},
                         {"road1": np.array([[0.0, 0.0], [40.0, 0.0], [60.0, 20.0]]), "road2": np.array([[40.0, 0.0], [90.0, 0.0]])})
        self.assertAlmostEqual(float(xy[-1, 1]), dv.LEAD_M / np.sqrt(2.0), places=6)


class JoinTest(unittest.TestCase):
    """#960: across a join the distance is the road's: a sideways step between two pieces' lines is no length."""

    @staticmethod
    def values(x0=41.0, aside=0.0, up=0.0):
        """The metrics of a 40 m deck climbing 4 % and the deck its road goes on into from x0 on the same slope: that
        one's line aside m to its left, up m higher."""
        from types import SimpleNamespace

        def deck(fid, a, b, y, dz):
            x = np.arange(a, b + 0.5, 1.0)
            return SimpleNamespace(surface="bridge", fid=fid, spec=SimpleNamespace(cls="motorway"),
                                   xy=np.c_[x, np.full(len(x), y)], z=10.0 + 0.04 * x + dz)
        a, b = deck("road1", 0.0, 40.0, 0.0, 0.0), deck("road2", x0, x0 + 40.0, aside, up)
        nodes = {"road1": [(1, 0.0, 0.0), (7, 40.0, 0.0)], "road2": [(7, 40.0, 0.0)]}
        got = {}
        report = SimpleNamespace(add=lambda where, xy, z, inside, centre: got.update(
            {m: float(fn(z, "motorway")[0].max()) for m, (_l, _t, fn, _on) in dv.METRICS.items()}))
        dv._measure_structure(report, a, [a, b], lambda q: np.full(len(q), -50.0), nodes,
                              {"road1": a.xy, "road2": b.xy})
        return got

    def test_pieces_side_by_side_measure_as_one_straight_road(self):
        straight = self.values()
        self.assertAlmostEqual(straight["grade"], 0.04, places=6)
        for x0 in (41.0, 40.4, 40.001):
            got = self.values(x0=x0, aside=1.9)
            for m in dv.METRICS:
                self.assertAlmostEqual(got[m], straight[m], places=6, msg=(x0, m))

    def test_a_height_difference_at_the_join_is_a_step_in_full(self):
        want = self.values(up=0.15)
        self.assertAlmostEqual(want["step_m"], 0.15, places=6)
        for x0 in (41.0, 40.4, 40.001):         # (whatever the metres along the road between the two)
            got = self.values(x0=x0, aside=1.9, up=0.15)
            for m in dv.METRICS:
                self.assertAlmostEqual(got[m], want[m], places=6, msg=(x0, m))

    def test_a_bend_keeps_its_length(self):
        from types import SimpleNamespace
        r = 25.0                                # (a road climbing 4 % round a bend, its deck the first 40 m of it)
        s = np.arange(0.0, 60.5, 0.5)
        line = np.c_[r * np.sin(s / r), r - r * np.cos(s / r)]
        ground = lambda q: 10.0 + 0.04 * r * np.arctan2(q[:, 0], r - q[:, 1])       # noqa: E731
        on = np.arange(10.0, 41.0)
        xy = np.c_[r * np.sin(on / r), r - r * np.cos(on / r)]
        st = SimpleNamespace(surface="bridge", fid="road1", spec=None, xy=xy, z=ground(xy))
        path, z = dv.structure_path(st, [st], ground, {}, {"road1": line})
        self.assertEqual(len(path), len(on) + 2 * dv.LEAD_M)
        np.testing.assert_allclose(np.diff(z), 0.04, atol=1e-4)


class DrawnLineTest(unittest.TestCase):
    """#960: a road's ground, its deck and the ground a deck goes on over are measured on the line the game draws them on."""

    def test_a_shifted_road_and_its_deck_are_one_line(self):
        from types import SimpleNamespace

        import roads
        from test_placement import east_with_deck
        from test_roads import FRAME

        f = east_with_deck(True)            # (eB, placed 2 m south of its map line at y -6.7, onto its 60 m bridge eD)
        flat = lambda q: np.full(len(q), 10.0)      # noqa: E731
        x = np.linspace(150.0, 210.0, 7)
        part = ("eD", roads.bridge_specs(f)[1], np.c_[x, np.full(len(x), -6.7)], np.full(len(x), 10.0), 0.0)
        (deck,) = dv._drawn_decks(SimpleNamespace(parts=lambda cells, box: [part]), [f], None, FRAME, roads)
        np.testing.assert_allclose(deck[2][:, 1], -8.7, atol=0.05)
        np.testing.assert_array_equal(deck[3], part[3])

        tracks = {}
        report = SimpleNamespace(add=lambda where, xy, z, inside, centre: tracks.update({where["part"]: xy} if centre else {}))
        dv._measure_ground(report, [f], FRAME, flat, roads)
        np.testing.assert_allclose(tracks["eB"][tracks["eB"][:, 0] > 100.0][:, 1], -8.7, atol=0.05)

        st = dv._structure("bridge", *deck[:4], flat)
        lines = dv.road_lines([f], FRAME, roads)
        lead, _z = dv._lead(st, True, [st], flat, {}, lines)
        np.testing.assert_allclose(lead[:, 1], -8.7, atol=0.05)
        self.assertIsNone(roads.road_specs(f)[1])       # (a deck from end to end, no ground spec: it has its line too, #967)
        np.testing.assert_allclose(lines["eD"][:, 1], -8.7, atol=0.05)


if __name__ == "__main__":
    unittest.main()
