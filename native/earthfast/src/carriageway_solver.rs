//! Coupled road profiles: the existing banded quadratic objective with hard linear road-design constraints.
//! An unconstrained banded solve handles already-feasible profiles; Clarabel's native sparse QP handles the rest.
use clarabel::algebra::CscMatrix;
use clarabel::solver::{
    DefaultSettings, DefaultSolver, IPSolver, NonnegativeConeT, SolverStatus, ZeroConeT,
};

const W_MIN: f64 = 1.0e-3;

#[derive(Clone, Copy)]
pub struct Parameters {
    pub grade: f64,
    pub k: f64,
    pub lam: f64,
    pub step: f64,
    pub length: f64,
}

#[derive(Clone, Copy, Debug)]
pub struct Coupling {
    pub a: usize,
    pub b: usize,
    pub inequality: bool,
    pub value: f64,
}

pub struct Problem {
    pub target: Vec<f64>,
    pub weight: Vec<f64>,
    pub lower: Vec<f64>,
    pub upper: Vec<f64>,
    pub offsets: Vec<usize>,
    pub parameters: Vec<Parameters>,
    pub couplings: Vec<Coupling>,
}

#[derive(Default, Debug)]
pub struct Diagnostics {
    pub status: String,
    pub backend: &'static str,
    pub rounds: usize,
    pub converged: bool,
    pub infeasible: bool,
    pub feasible: bool,
    pub grade_excess: f64,
    pub curve_excess: f64,
    pub lower_shortfall: f64,
    pub upper_excess: f64,
    pub junction_gap: f64,
    pub clearance_shortfall: f64,
    pub objective_nnz: usize,
    pub constraint_nnz: usize,
    pub constraint_rows: usize,
    pub factor_nnz: usize,
}

struct Factor {
    l0: Vec<f64>,
    l1: Vec<f64>,
    l2: Vec<f64>,
}

impl Factor {
    fn new(a0: &[f64], a1: &[f64], a2: &[f64]) -> Result<Self, String> {
        let n = a0.len();
        let mut out = Self {
            l0: vec![0.; n],
            l1: vec![0.; n],
            l2: vec![0.; n],
        };
        for i in 0..n {
            if i >= 2 {
                out.l2[i] = a2[i - 2] / out.l0[i - 2];
            }
            if i >= 1 {
                out.l1[i] = (a1[i - 1]
                    - if i >= 2 {
                        out.l2[i] * out.l1[i - 1]
                    } else {
                        0.
                    })
                    / out.l0[i - 1];
            }
            let pivot = a0[i] - out.l1[i] * out.l1[i] - out.l2[i] * out.l2[i];
            if !pivot.is_finite() || pivot <= 0. {
                return Err("carriageway objective lost positive definiteness".into());
            }
            out.l0[i] = pivot.sqrt();
        }
        Ok(out)
    }

    fn solve_into(&self, rhs: &[f64], out: &mut [f64]) {
        for i in 0..rhs.len() {
            let mut v = rhs[i];
            if i >= 1 {
                v -= self.l1[i] * out[i - 1];
            }
            if i >= 2 {
                v -= self.l2[i] * out[i - 2];
            }
            out[i] = v / self.l0[i];
        }
        for i in (0..rhs.len()).rev() {
            let mut v = out[i];
            if i + 1 < rhs.len() {
                v -= self.l1[i + 1] * out[i + 1];
            }
            if i + 2 < rhs.len() {
                v -= self.l2[i + 2] * out[i + 2];
            }
            out[i] = v / self.l0[i];
        }
    }
}

#[derive(Clone, Copy)]
struct Row {
    index: [usize; 3],
    coeff: [f64; 3],
    len: usize,
    rhs: f64,
}

fn bounds(mut row: Row, lo: f64, hi: f64, equalities: &mut Vec<Row>, inequalities: &mut Vec<Row>) {
    if lo == hi {
        row.rhs = lo;
        equalities.push(row);
        return;
    }
    if hi.is_finite() {
        row.rhs = hi;
        inequalities.push(row);
    }
    if lo.is_finite() {
        row.rhs = -lo;
        for c in &mut row.coeff {
            *c = -*c;
        }
        inequalities.push(row);
    }
}

// Check the original, unscaled road constraints independently of Clarabel's
// status, assembled rows, equilibration and internal residuals.
fn measure(problem: &Problem, z: &[f64]) -> Diagnostics {
    let mut d = Diagnostics::default();
    if z.len() != problem.target.len() || z.iter().any(|v| !v.is_finite()) {
        return d;
    }
    d.feasible = true;
    for (i, p) in problem.parameters.iter().enumerate() {
        let q = &z[problem.offsets[i]..problem.offsets[i + 1]];
        let g = p.grade * p.step;
        let curve = p.step * p.step / (p.k * 100.);
        for w in q.windows(2) {
            let excess = ((w[1] - w[0]).abs() - g).max(0.);
            d.grade_excess = d.grade_excess.max(excess / p.step);
            d.feasible &= excess <= g * 0.02 + 1e-3;
        }
        for w in q.windows(3) {
            let excess = ((w[0] - 2. * w[1] + w[2]).abs() - curve).max(0.);
            d.curve_excess = d.curve_excess.max(excess / (p.step * p.step));
            d.feasible &= excess <= curve * 0.05 + 1e-4;
        }
    }
    for (i, &v) in z.iter().enumerate() {
        d.lower_shortfall = d.lower_shortfall.max((problem.lower[i] - v).max(0.));
        d.upper_excess = d.upper_excess.max((v - problem.upper[i]).max(0.));
    }
    for c in &problem.couplings {
        let gap = z[c.a] - z[c.b];
        d.feasible &= gap.is_finite();
        if c.inequality {
            d.clearance_shortfall = d.clearance_shortfall.max((c.value - gap).max(0.));
        } else {
            d.junction_gap = d.junction_gap.max(gap.abs());
        }
    }
    d.feasible &= d.lower_shortfall <= 0.02
        && d.upper_excess <= 0.02
        && d.junction_gap <= 0.02
        && d.clearance_shortfall <= 0.02;
    d
}

pub fn solve(problem: &Problem, rounds: usize) -> Result<(Option<Vec<f64>>, Diagnostics), String> {
    let n = problem.target.len();
    if problem
        .lower
        .iter()
        .zip(&problem.upper)
        .any(|(lo, hi)| lo > hi)
    {
        return Ok((
            None,
            Diagnostics {
                backend: "banded",
                status: "InconsistentBounds".into(),
                infeasible: true,
                ..Default::default()
            },
        ));
    }
    let (mut pr, mut pc, mut pv) = (
        Vec::with_capacity(3 * n),
        Vec::with_capacity(3 * n),
        Vec::with_capacity(3 * n),
    );
    let mut q = vec![0.; n];
    let mut z = vec![0.; n];
    let (mut eq, mut ineq) = (Vec::new(), Vec::new());
    for (chain, p) in problem.parameters.iter().enumerate() {
        let (a, b) = (problem.offsets[chain], problem.offsets[chain + 1]);
        let count = b - a;
        let mut a0: Vec<_> = problem.weight[a..b].iter().map(|w| w.max(W_MIN)).collect();
        let mut a1 = vec![0.; count.saturating_sub(1)];
        let mut a2 = vec![0.; count.saturating_sub(2)];
        for i in 0..count {
            q[a + i] = -a0[i] * problem.target[a + i];
        }
        let grade = p.grade * p.step;
        let step_sq = p.step * p.step;
        let curve = step_sq / (p.k * 100.);
        if !grade.is_finite() || !curve.is_finite() || !step_sq.is_finite() || step_sq == 0. {
            return Err("invalid carriageway constraint scale".into());
        }
        for i in 0..count.saturating_sub(1) {
            a0[i] += p.length;
            a0[i + 1] += p.length;
            a1[i] -= p.length;
            bounds(
                Row {
                    index: [a + i, a + i + 1, 0],
                    coeff: [-1., 1., 0.],
                    len: 2,
                    rhs: 0.,
                },
                -grade,
                grade,
                &mut eq,
                &mut ineq,
            );
        }
        for i in 0..count.saturating_sub(2) {
            a0[i] += p.lam;
            a0[i + 1] += 4. * p.lam;
            a0[i + 2] += p.lam;
            a1[i] -= 2. * p.lam;
            a1[i + 1] -= 2. * p.lam;
            a2[i] += p.lam;
            bounds(
                Row {
                    index: [a + i, a + i + 1, a + i + 2],
                    coeff: [1., -2., 1.],
                    len: 3,
                    rhs: 0.,
                },
                -curve,
                curve,
                &mut eq,
                &mut ineq,
            );
        }
        for i in 0..count {
            pr.push(a + i);
            pc.push(a + i);
            pv.push(a0[i]);
            if i > 0 {
                pr.push(a + i - 1);
                pc.push(a + i);
                pv.push(a1[i - 1]);
            }
            if i > 1 {
                pr.push(a + i - 2);
                pc.push(a + i);
                pv.push(a2[i - 2]);
            }
            bounds(
                Row {
                    index: [a + i, 0, 0],
                    coeff: [1., 0., 0.],
                    len: 1,
                    rhs: 0.,
                },
                problem.lower[a + i],
                problem.upper[a + i],
                &mut eq,
                &mut ineq,
            );
        }
        let factor = Factor::new(&a0, &a1, &a2)?;
        let rhs: Vec<_> = q[a..b].iter().map(|v| -v).collect();
        factor.solve_into(&rhs, &mut z[a..b]);
    }
    let mut d = measure(problem, &z);
    d.backend = "banded";
    let exact = d.grade_excess <= 1e-10
        && d.curve_excess <= 1e-12
        && d.lower_shortfall <= 1e-8
        && d.upper_excess <= 1e-8
        && d.junction_gap <= 1e-8
        && d.clearance_shortfall <= 1e-8;
    if exact && d.feasible {
        d.status = "Unconstrained".into();
        d.converged = true;
        return Ok((Some(z), d));
    }
    if q.iter().any(|v| !v.is_finite()) {
        return Err("non-finite carriageway objective".into());
    }
    // Couplings can arrive from a set of crossings. Fix their row order before
    // AMD ordering and floating-point factorization. Identical keys give identical rows.
    let mut couplings: Vec<_> = problem.couplings.iter().collect();
    couplings.sort_unstable_by(|l, r| {
        (l.a, l.b, l.inequality)
            .cmp(&(r.a, r.b, r.inequality))
            .then_with(|| l.value.total_cmp(&r.value))
    });
    for c in couplings {
        let row = Row {
            index: [c.a, c.b, 0],
            coeff: [1., -1., 0.],
            len: 2,
            rhs: 0.,
        };
        if c.inequality {
            bounds(row, c.value, f64::INFINITY, &mut eq, &mut ineq);
        } else {
            bounds(row, 0., 0., &mut eq, &mut ineq);
        }
    }
    let pmat = CscMatrix::new_from_triplets(n, n, pr, pc, pv);
    let neq = eq.len();
    let nineq = ineq.len();
    let (mut ar, mut ac, mut av) = (Vec::new(), Vec::new(), Vec::new());
    let mut rhs = Vec::with_capacity(neq + nineq);
    for (i, row) in eq.iter().chain(&ineq).enumerate() {
        rhs.push(row.rhs);
        for j in 0..row.len {
            ar.push(i);
            ac.push(row.index[j]);
            av.push(row.coeff[j]);
        }
    }
    let amat = CscMatrix::new_from_triplets(rhs.len(), n, ar, ac, av);
    let settings = DefaultSettings {
        verbose: false,
        max_iter: rounds.min(u32::MAX as usize) as u32,
        // Lock the numerical path to the serial Rust QDLDL implementation.
        // The remaining defaults are fixed by the Clarabel version in Cargo.lock.
        time_limit: f64::INFINITY,
        max_threads: 1,
        tol_feas: 1e-9,
        tol_gap_abs: 1e-8,
        tol_gap_rel: 1e-9,
        direct_solve_method: "qdldl".into(),
        ..Default::default()
    };
    let cones = [ZeroConeT(neq), NonnegativeConeT(nineq)];
    let mut solver =
        DefaultSolver::new(&pmat, &q, &amat, &rhs, &cones, settings).map_err(|e| e.to_string())?;
    solver.solve();
    let status = solver.solution.status;
    let infeasible = matches!(
        status,
        SolverStatus::PrimalInfeasible
            | SolverStatus::AlmostPrimalInfeasible
            | SolverStatus::DualInfeasible
            | SolverStatus::AlmostDualInfeasible
    );
    // An infeasibility certificate has different units from road heights.
    let mut d = if infeasible {
        Diagnostics::default()
    } else {
        measure(problem, &solver.solution.x)
    };
    d.backend = "sparse_qp";
    d.objective_nnz = pmat.nnz();
    d.constraint_nnz = amat.nnz();
    d.constraint_rows = amat.m;
    d.status = format!("{status:?}");
    d.rounds = solver.solution.iterations as usize;
    d.infeasible = infeasible;
    d.factor_nnz = solver.info.linsolver.nnzL;
    if matches!(status, SolverStatus::Solved | SolverStatus::AlmostSolved) {
        if d.feasible {
            d.converged = true;
            return Ok((Some(solver.solution.x), d));
        }
        d.status = "ConstraintViolation".into();
    }
    Ok((None, d))
}

#[cfg(test)]
mod tests {
    use super::*;

    // The finite upper bound forces the sparse path. This reproduces a later
    // region stage arriving after the former shared deadline, without a sleep.
    fn bounded_road() -> Problem {
        Problem {
            target: vec![12., 9., 8., 9., 12.],
            weight: vec![1.; 5],
            lower: vec![f64::NEG_INFINITY; 5],
            upper: vec![
                f64::INFINITY,
                f64::INFINITY,
                4.,
                f64::INFINITY,
                f64::INFINITY,
            ],
            offsets: vec![0, 5],
            parameters: vec![Parameters {
                grade: 0.05,
                k: 30.,
                lam: 2.,
                step: 4.,
                length: 1.,
            }],
            couplings: vec![],
        }
    }

    #[test]
    fn previously_exhausted_region_stage() {
        let problem = bounded_road();
        let (heights, d) = solve(&problem, 150).unwrap();
        assert_eq!(d.status, "Solved");
        assert_eq!(d.backend, "sparse_qp");
        assert!(d.converged && d.feasible && d.rounds > 0 && d.rounds <= 150);
        let z = heights.unwrap();
        assert!((z[2] - 4.).abs() < 1e-7);
        // Shared golden for every target, including parallel test runs.
        assert_eq!(
            z.iter().map(|v| v.to_bits()).collect::<Vec<_>>(),
            [
                0x4010_0aec_33e2_b63c,
                0x4010_02bb_0cf9_195d,
                0x4010_0000_0000_52c7,
                0x4010_02bb_0cf9_195e,
                0x4010_0aec_33e2_b63d,
            ]
        );
    }

    #[test]
    fn reordered_couplings_give_identical_bits() {
        let mut problem = bounded_road();
        problem.couplings = vec![
            Coupling {
                a: 4,
                b: 0,
                inequality: false,
                value: 0.,
            },
            Coupling {
                a: 0,
                b: 2,
                inequality: true,
                value: 0.005,
            },
            Coupling {
                a: 1,
                b: 3,
                inequality: false,
                value: 0.,
            },
            Coupling {
                a: 4,
                b: 2,
                inequality: true,
                value: 0.005,
            },
        ];
        let (first, d1) = solve(&problem, 150).unwrap();
        problem.couplings.reverse();
        let (second, d2) = solve(&problem, 150).unwrap();
        assert_eq!(d1.status, d2.status);
        assert_eq!(d1.rounds, d2.rounds);
        let bits = |z: Vec<f64>| z.into_iter().map(f64::to_bits).collect::<Vec<_>>();
        assert_eq!(bits(first.unwrap()), bits(second.unwrap()));
    }

    #[test]
    fn contradictory_clearance_has_no_profile() {
        let mut problem = bounded_road();
        problem.couplings = vec![
            Coupling {
                a: 0,
                b: 4,
                inequality: true,
                value: 1.,
            },
            Coupling {
                a: 4,
                b: 0,
                inequality: true,
                value: 1.,
            },
        ];
        let (z, d) = solve(&problem, 150).unwrap();
        assert!(z.is_none());
        assert_eq!(d.status, "PrimalInfeasible");
        assert!(d.infeasible && !d.converged && !d.feasible);
    }

    #[test]
    fn iteration_cap_withholds_partial_iterate() {
        let (z, d) = solve(&bounded_road(), 1).unwrap();
        assert!(z.is_none());
        assert_eq!(d.status, "MaxIterations");
        assert_eq!(d.rounds, 1);
        assert!(!d.converged && !d.infeasible);
    }

    #[test]
    fn optimizer_success_is_rejected_if_world_bounds_fail() {
        // At this offset the reduced relative tolerance accepts iteration five.
        // Its 2.17 cm upper-bound error exceeds the planner's 2 cm tolerance.
        let problem = Problem {
            target: vec![2e7, 1e7],
            weight: vec![1.; 2],
            lower: vec![f64::NEG_INFINITY; 2],
            upper: vec![1e7, 1e7 + 1.],
            offsets: vec![0, 2],
            parameters: bounded_road().parameters,
            couplings: vec![],
        };
        let (z, d) = solve(&problem, 5).unwrap();
        assert!(z.is_none());
        assert_eq!(d.status, "ConstraintViolation");
        assert!(!d.feasible && !d.converged && !d.infeasible);
        assert!(d.upper_excess > 0.02);
    }

    #[test]
    fn inconsistent_bounds_within_tolerance_still_fail() {
        let mut problem = bounded_road();
        problem.lower[2] = problem.upper[2] + 0.001;
        let (z, d) = solve(&problem, 150).unwrap();
        assert!(z.is_none());
        assert_eq!(d.status, "InconsistentBounds");
        assert!(d.infeasible && !d.feasible);
    }

    #[test]
    fn checks_every_constraint_in_world_units() {
        let mut problem = bounded_road();
        // Each change violates a different constraint while the others still hold.
        let flat = [4.; 5];
        assert!(measure(&problem, &flat).feasible);
        let grade = measure(&problem, &[3., 3.5, 4., 4.5, 5.]);
        assert!(!grade.feasible && grade.grade_excess > 0.);
        let curve = measure(&problem, &[4., 4., 3.9, 4., 4.]);
        assert!(!curve.feasible && curve.curve_excess > 0.);
        let upper = measure(&problem, &[5.; 5]);
        assert!(!upper.feasible && upper.upper_excess == 1.);
        problem.lower[0] = 5.;
        let lower = measure(&problem, &flat);
        assert!(!lower.feasible && lower.lower_shortfall == 1.);
        problem.lower[0] = f64::NEG_INFINITY;
        problem.couplings.push(Coupling {
            a: 4,
            b: 0,
            inequality: false,
            value: 0.,
        });
        let junction = measure(&problem, &[3.8, 3.9, 4., 4.1, 4.2]);
        assert!(!junction.feasible && junction.junction_gap > 0.39);
        problem.couplings[0].inequality = true;
        problem.couplings[0].value = 2.;
        let clearance = measure(&problem, &flat);
        assert!(!clearance.feasible && clearance.clearance_shortfall == 2.);
    }

    #[test]
    fn nonfinite_candidate_cannot_pass_the_banded_fast_path() {
        let mut problem = bounded_road();
        problem.target[0] = f64::MAX;
        problem.weight[0] = 2.; // Both inputs are finite, their product overflows.
        assert!(solve(&problem, 150).is_err());
    }

    #[test]
    fn banded_factor_solves_known_system() {
        let factor = Factor::new(&[5., 6., 7., 8.], &[-1., 0.5, -2.], &[0.2, 0.3]).unwrap();
        let expected = [1., 2., 3., 4.];
        let rhs = [
            5. - 2. + 0.6,
            -1. + 12. + 1.5 + 1.2,
            0.2 + 1. + 21. - 8.,
            0.6 - 6. + 32.,
        ];
        let mut z = [0.; 4];
        factor.solve_into(&rhs, &mut z);
        for (got, want) in z.iter().zip(expected) {
            assert!((got - want).abs() < 1e-12);
        }
    }
}
