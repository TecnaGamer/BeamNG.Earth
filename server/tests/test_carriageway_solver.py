"""Constrained native road profiles; synthetic regressions, including the opt-in grading consumer."""
import concurrent.futures
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

# run_tests runs modules in separate processes: exercise carriageways even when the product default is off. Put back
# when the module is done (tearDownModule): in one process (unittest discover) the switches leaked into the later
# modules' worker processes and test_drivability scored 18 sites with carriageways on.
_ENV_BEFORE = {k: os.environ.get(k) for k in ("BNE_INTERCHANGE", "BNE_CARRIAGEWAYS")}
os.environ["BNE_INTERCHANGE"] = "1"
os.environ["BNE_CARRIAGEWAYS"] = "on"


def tearDownModule():
    for k, v in _ENV_BEFORE.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import carriageways as cw
import fast
import grading
import plancache
import revisit
import test_carriageways as legacy
import test_grading
import test_roads
from carriageway_cases import cases, residuals


def road(target, **options):
    t = np.asarray(target, np.float64)
    return dict(t=t, w=np.ones(len(t)), grade=.5, K=.2, lam=2., length=1., **options)


class NativeProfilesTest(unittest.TestCase):
    def solve(self, roads, couplings=(), **options):
        info = {}
        z = cw.solve(roads, couplings, diagnostics=info, **options)
        self.assertTrue(info["converged"], info)
        self.assertTrue(info["feasible"], info)
        return z, info

    def test_unconstrained_matches_independent_dense_objective(self):
        t = np.array([3., 1., -2., 0., 2., 1., 4.])
        c = road(t)
        d1, d2 = np.diff(np.eye(len(t)), axis=0), np.diff(np.eye(len(t)), n=2, axis=0)
        h = np.diag(c["w"]) + c["length"] * d1.T @ d1 + c["lam"] * d2.T @ d2
        (z,), info = self.solve([c])
        np.testing.assert_allclose(z, np.linalg.solve(h, c["w"] * t), atol=1e-11)
        self.assertEqual(info["backend"], "banded")

    def test_analytic_junction_and_clearance(self):
        a, b = road([0.]), road([10.])
        z, _ = self.solve([a, b], [(0, -1, 1, 0, "eq", 0.)])
        np.testing.assert_allclose(np.concatenate(z), [5., 5.], atol=1e-6)
        z, _ = self.solve([a, a], [(0, 0, 1, -1, "ge", 7.)])
        np.testing.assert_allclose(np.concatenate(z), [3.5, -3.5], atol=1e-6)

    def test_empty_short_noncontiguous_and_missing_bounds(self):
        self.assertEqual(self.solve([])[0], [])
        z, _ = self.solve([road([]), road([3.]), road([1., 2.])])
        self.assertEqual([len(q) for q in z], [0, 1, 2])
        c = road(np.arange(12.)[::2], lo=np.full(6, np.nan), hi=np.full(6, np.nan))
        self.assertFalse(c["t"].flags.c_contiguous)
        z, _ = self.solve([c])
        self.assertTrue(np.isfinite(z[0]).all())

    def test_scalar_hard_bound_and_zero_weights(self):
        c = road([30.], lo=[-2.], hi=[5.])
        c["w"][:] = 0.
        (z,), _ = self.solve([c])
        self.assertAlmostEqual(z[0], 5., delta=1e-5)

    def test_feasible_corridors_and_sparse_storage(self):
        for name, (roads, couplings) in cases().items():
            with self.subTest(case=name):
                z, info = self.solve(roads, couplings)
                errors = residuals(roads, couplings, z)
                for metric, error in errors.items():
                    self.assertLess(error, 1e-5, (metric, errors, info))
                n = sum(len(c["t"]) for c in roads)
                self.assertLessEqual(info["objective_nnz"], 3 * n)
                self.assertLessEqual(info["constraint_nnz"], 12 * n + 2 * len(couplings))

    def test_impossible_bounds_and_clearance_cycle_are_not_heights(self):
        for roads, couplings in [([road([20.], lo=[30.], hi=[10.])], []),
                                 ([road([20.]), road([20.])],
                                  [(0, 0, 1, 0, "ge", 7.), (1, 0, 0, 0, "ge", 7.)])]:
            info = {}
            with self.assertLogs(cw.log, level="WARNING"), self.assertRaisesRegex(RuntimeError, "Infeasible|Bounds"):
                cw.solve(roads, couplings, diagnostics=info)
            self.assertTrue(info["infeasible"], info)
            self.assertFalse(info["converged"], info)

    def test_expired_deadline_and_iteration_cap(self):
        c = road([30.], hi=[5.])
        (z,), info = self.solve([c], deadline=0.)
        self.assertAlmostEqual(z[0], 5., delta=1e-5)
        self.assertFalse(info["timed_out"], info)
        info = {}
        with self.assertLogs(cw.log, level="WARNING"), self.assertRaisesRegex(RuntimeError, "MaxIterations"):
            cw.solve([c], rounds=1, diagnostics=info)
        self.assertFalse(info["converged"], info)
        self.assertEqual(info["rounds"], 1)

    def test_invalid_inputs_fail_before_native_indexing(self):
        for key, value in [("w", [1.]), ("t", [[1., 2.]]), ("lo", [1.]),
                           ("hi", [-np.inf, 0.]), ("grade", -1.), ("K", 0.),
                           ("step", 0.), ("lam", -1.), ("length", np.nan), ("t", [np.inf, 0.])]:
            c = road([1., 2.]); c[key] = value
            with self.subTest(key=key, value=value), self.assertRaises((ValueError, TypeError)):
                cw.solve([c])
        # Aggregate lengths can match while individual chains' arrays are misaligned.
        a, b = road([0., 1.]), road([2., 3.]); a["w"], b["w"] = [1.], [1., 1., 1.]
        with self.assertRaises(ValueError): cw.solve([a, b])
        for cp in [(2, 0, 0, 0, "eq", 0.), (0, 2, 0, 0, "eq", 0.),
                   (0, -3, 0, 0, "eq", 0.), (0, 0, 0, 1, "bad", 0.), (0, 0, 0, 1, "ge", np.nan)]:
            with self.subTest(cp=cp), self.assertRaises(ValueError): cw.solve([road([1., 2.])], [cp])
        with self.assertRaises(ValueError): cw.solve([road([1.])], rounds=0)
        with self.assertRaises(ValueError): cw.solve([road([1.])], deadline=np.nan)
        a = np.zeros(2)
        with self.assertRaises(ValueError):
            fast._ef.carriageway_profiles(a, a, a, a, np.array([0, 3], np.int64), np.ones((1, 5)),
                                         np.empty((0, 5), np.int64), np.empty(0), 10, 1.)

    def test_repeatable_concurrent_calls_leave_inputs_unchanged(self):
        roads, couplings = cases()["stacked_corridor"]
        original = [c["t"].copy() for c in roads]
        expected = cw.solve(roads, couplings)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: cw.solve(roads, couplings), range(4)))
        for z in results:
            for got, want in zip(z, expected): np.testing.assert_array_equal(got, want)
        for c, want in zip(roads, original): np.testing.assert_array_equal(c["t"], want)

    @unittest.skipUnless(__import__("importlib.util").util.find_spec("scipy"), "SciPy (the test-only reference) not installed")
    def test_small_qp_matches_independent_slsqp(self):
        # A dense, independently assembled reference for small constrained systems, never used at runtime.
        from scipy.optimize import minimize
        for seed in range(3):
            rng = np.random.default_rng(seed)
            roads = [road(rng.normal(0., 2., 5), lo=np.full(5, -3.), hi=np.full(5, 3.)) for _ in range(2)]
            cp = [(0, -1, 1, 0, "eq", 0.), (0, 1, 1, 3, "ge", 1.)]
            target = np.concatenate([c["t"] for c in roads])
            h = np.zeros((10, 10)); a = []; b = []
            for k, c in enumerate(roads):
                d1, d2 = np.diff(np.eye(5), axis=0), np.diff(np.eye(5), n=2, axis=0)
                h[k*5:k*5+5, k*5:k*5+5] = np.eye(5) + d1.T @ d1 + 2. * d2.T @ d2
                for d, limit in [(d1, c["grade"] * 4.), (d2, 16. / (c["K"] * 100))]:
                    for row in d:
                        r = np.zeros(10); r[k*5:k*5+5] = row
                        a.extend([r, -r]); b.extend([limit, limit])
            eq = np.zeros(10); eq[4], eq[5] = 1., -1.
            ge = np.zeros(10); ge[1], ge[8] = 1., -1.
            a, b = np.asarray(a), np.asarray(b)
            objective = lambda z: .5 * z @ h @ z - target @ z
            reference = minimize(objective, np.zeros(10), jac=lambda z: h @ z - target,
                                 method="SLSQP", bounds=[(-3., 3.)] * 10,
                                 constraints=[dict(type="ineq", fun=lambda z: b-a@z, jac=lambda z: -a),
                                              dict(type="eq", fun=lambda z: eq@z, jac=lambda z: eq),
                                              dict(type="ineq", fun=lambda z: ge@z-1., jac=lambda z: ge)],
                                 options=dict(ftol=1e-11, maxiter=500))
            self.assertTrue(reference.success, reference.message)
            z, _ = self.solve(roads, cp)
            np.testing.assert_allclose(np.concatenate(z), reference.x, atol=2e-5)


class GradingConsumerTest(legacy.StackTest):
    def planner(self, root):
        f = test_roads.features([[(-200., 0.), (200., 0.)]], ["motorway"])
        planner = grading._Planner(test_roads.FRAME, test_grading.FakeMD(f), lambda la, lo: np.full(np.shape(la), 10.))
        planner.shared = plancache.PlanCache(root, "test")
        return planner

    def read_failed_road(self, planner):
        line = np.array([[-200., 0.], [200., 0.]])
        with revisit.scope() as plan:
            self.assertIsNone(planner._cw_z_at(line, line))
        self.assertFalse(plan.complete)

    def test_failed_region_marker_faults_maker_and_readers(self):
        with tempfile.TemporaryDirectory() as root:
            writer = self.planner(root)
            with mock.patch.object(cw, "solve", side_effect=cw.SolveFailure("MaxIterations")) as solve:
                self.read_failed_road(writer)
                solve.assert_called_once()
            reader = self.planner(root)
            with mock.patch.object(reader, "_cw_region_calc") as calc:
                self.read_failed_road(reader)      # on disk
                self.read_failed_road(reader)      # in memory
                calc.assert_not_called()

    def test_short_input_and_transient_exception_are_not_shared(self):
        def short_solve(*args, **kwargs):
            revisit.fault()
            raise cw.SolveFailure("MaxIterations")

        for failure in (short_solve, OSError("source unavailable")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as root:
                with mock.patch.object(cw, "solve", side_effect=failure) as solve:
                    self.read_failed_road(self.planner(root))
                    self.read_failed_road(self.planner(root))
                self.assertEqual(solve.call_count, 2)

    def chain(self, start, end, bridge):
        line = np.array([start, end], np.float64)
        key = ("b" if bridge else "g", *start, *end)
        part = (key, line, bridge, "motorway", None, float(bridge), 4.)
        return [part], [(0, False)]

    def test_tied_stage_refunds_preliminary_rounds(self):
        # Two same-level decks cross midway. The final call adds a clearance coupling.
        for samples, over_budget in [(12_150, False), (20_000, True)]:
            half_span = (samples // 2 - 1) * cw.STEP_M / 2
            chains = [self.chain((-half_span, 0), (half_span, 0), True),
                      self.chain((0, -half_span), (0, half_span), True)]
            with self.subTest(samples=samples), tempfile.TemporaryDirectory() as root:
                planner = self.planner(root)
                planner.elev = planner.elev_raw
                with mock.patch.object(planner, "_cell_enu", return_value={"bridges": [], "ground": []}), \
                        mock.patch.object(cw, "solve", wraps=cw.solve) as solve:
                    if over_budget:
                        # The preliminary reservation fits exactly. Even one added coupling exceeds the cap.
                        with self.assertRaisesRegex(cw.SolveFailure, "region work limit"):
                            planner._cw_cluster_solve(chains)
                        self.assertEqual(solve.call_count, 1)
                    else:
                        profiles = planner._cw_cluster_solve(chains)
                        self.assertEqual(sum(len(z) for xy, z in profiles.values()), samples)
                        self.assertEqual(solve.call_count, 2)
                        final_rounds = solve.call_args.kwargs["diagnostics"]["rounds"]
                        self.assertGreater(final_rounds, 0)
                        self.assertLess(final_rounds, cw.ROUNDS)
                    self.assertEqual(solve.call_args_list[0].kwargs["diagnostics"]["rounds"], 0)

    def test_region_work_limit_is_inclusive_and_cumulative(self):
        # Six ground samples and a junction, then seven independent bridge samples.
        chains = [self.chain((0, 0), (8, 0), False), self.chain((8, 0), (16, 0), False),
                  self.chain((0, 100), (24, 100), True)]

        def solve_level(data, couplings, *, rounds, diagnostics):
            diagnostics["rounds"] = 2 if couplings else rounds
            return [d["t"] for d in data]

        reservation = 7 * cw.ROUNDS
        ground_charge = 7 * 2
        with tempfile.TemporaryDirectory() as root:
            planner = self.planner(root)
            planner.elev = planner.elev_raw
            with mock.patch.object(planner, "_cell_enu", return_value={"bridges": [], "ground": []}):
                for budget, calls in [(reservation - 1, 0), (ground_charge + reservation - 1, 1),
                                      (ground_charge + reservation, 2)]:
                    with self.subTest(budget=budget), mock.patch.object(cw, "REGION_WORK_LIMIT", budget), \
                            mock.patch.object(cw, "solve", side_effect=solve_level) as solve:
                        if calls == 2:
                            self.assertEqual(len(planner._cw_cluster_solve(chains)), len(chains))
                        else:
                            with self.assertRaisesRegex(cw.SolveFailure, "region work limit"):
                                planner._cw_cluster_solve(chains)
                        self.assertEqual(solve.call_count, calls)


if __name__ == "__main__": unittest.main()
