//! Profile comparisons and abutment measurements on borrowed deck geometry.
use crate::dm::{interp1, Dm};
use std::collections::BTreeMap;

type Point = [f64; 2];

fn distance(a: Point, b: Point) -> f64 {
    (b[0] - a[0]).dhypot(b[1] - a[1])
}

#[derive(Clone, Copy)]
pub struct Line<'a> {
    pub data: &'a [f64],
    pub stride: usize,
}

impl Line<'_> {
    pub fn len(self) -> usize {
        self.data.len() / self.stride
    }

    fn point(self, i: usize) -> Point {
        let k = i * self.stride;
        [self.data[k], self.data[k + 1]]
    }

    pub fn ends(self) -> [Point; 2] {
        [self.point(0), self.point(self.len() - 1)]
    }

    pub fn arc(self, single: bool) -> Vec<f64> {
        let mut s = Vec::with_capacity(self.len());
        let mut total = 0.;
        s.push(total);
        for i in 1..self.len() {
            let (a, b) = (self.point(i - 1), self.point(i));
            // The crossing solve took diff, hypot and cumsum before promotion.
            total = if single {
                let dx = (b[0] - a[0]) as f32;
                let dy = (b[1] - a[1]) as f32;
                (total as f32 + (dx as f64).dhypot(dy as f64) as f32) as f64
            } else {
                total + distance(a, b)
            };
            s.push(total);
        }
        s
    }

    pub fn grade(self, z: &[f64]) -> f64 {
        let mut grade: f64 = 0.;
        for i in 1..z.len() {
            let run = distance(self.point(i - 1), self.point(i));
            let g = (z[i] - z[i - 1]).abs() / run.max(0.5);
            // A NaN propagates through np.max for this whole part.
            if run.is_nan() || g.is_nan() {
                return f64::NAN;
            }
            grade = grade.max(g);
        }
        grade
    }

    pub fn no_worse(self, a: &[f64], b: &[f64], over: f64, grade: f64) -> bool {
        for i in 0..a.len() {
            if a[i].is_finite() != b[i].is_finite() {
                return false;
            }
            if !a[i].is_finite() {
                continue;
            }
            if b[i] > a[i] + over + 1e-9 {
                return false;
            }
            if i > 0 && a[i - 1].is_finite() {
                let ds = distance(self.point(i - 1), self.point(i));
                if ds.is_nan() {
                    continue;
                }
                let ds = ds.max(1e-6);
                if (b[i] - b[i - 1]).abs() / ds > (a[i] - a[i - 1]).abs() / ds + grade + 1e-9 {
                    return false;
                }
            }
        }
        true
    }

    pub fn step(self, z: &[f64], free: [bool; 2], limit: f64) -> f64 {
        if !free[0] && !free[1] {
            return 0.;
        }
        let arc = self.arc(false);
        let end = z.len() - 1;
        let run = limit.min(arc[end]).max(0.5);
        let mut g: f64 = 0.;
        if free[0] {
            g = g.max((interp1(run, &arc, z) - z[0]).abs() / run);
        }
        if free[1] {
            g = g.max((interp1(arc[end] - run, &arc, z) - z[end]).abs() / run);
        }
        g
    }
}

// Index one-metre bins once per solve. Each query visits at most nine bins
// and stops at its first neighbour. Count the other end of the same part too.
pub fn free_ends(ends: &[[Point; 2]]) -> Vec<[bool; 2]> {
    let cell = |[x, y]: Point| (x.floor() as i64, y.floor() as i64);
    let mut index: BTreeMap<_, Vec<_>> = BTreeMap::new();
    for (i, &p) in ends.iter().flatten().enumerate() {
        index.entry(cell(p)).or_default().push((i, p));
    }
    let free = |i: usize, p: Point| {
        let (x, y) = cell(p);
        for a in x.saturating_sub(1)..=x.saturating_add(1) {
            for b in y.saturating_sub(1)..=y.saturating_add(1) {
                if let Some(rows) = index.get(&(a, b)) {
                    if rows.iter().any(|&(j, q)| i != j && distance(p, q) < 0.75) {
                        return false;
                    }
                }
            }
        }
        true
    };
    ends.iter()
        .enumerate()
        .map(|(i, &[a, b])| [free(i * 2, a), free(i * 2 + 1, b)])
        .collect()
}

/// Asymmetric allclose: relative tolerance uses the old profile.
pub fn converged(new: &[f64], old: &[f64]) -> bool {
    new.iter().zip(old).all(|(&a, &b)| {
        a == b || (b.is_finite() && (a - b).abs() <= 0.02 + 1e-5 * b.abs()) || (a.is_nan() && b.is_nan())
    })
}

pub type Link = (usize, f64, usize, f64);

/// A curve solve already propagates grade requirements over joined levels.
/// Repeating that lift would ratchet a ramp under the upper deck upwards.
pub fn refine<T, E>(mut profile: T, curve: bool, mut solve: impl FnMut(&T) -> Result<(T, bool), E>) -> Result<T, E> {
    for _ in 0..if curve { 1 } else { 4 } {
        let (next, done) = solve(&profile)?;
        profile = next;
        if done {
            break;
        }
    }
    Ok(profile)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn joins_are_strict_and_include_both_ends() {
        let ends = [[[-0.25, 0.], [0.5, 0.]], [[-1., 0.], [-1.2, 0.]], [[3., 0.], [1.1, 0.]]];
        assert_eq!(free_ends(&ends), [[true, false], [false, false], [true, false]]);
    }

    #[test]
    fn five_metre_grade_and_profile_guard() {
        let line = Line {
            data: &[0., 0., 9., 1., 0., 4., 10., 0., 8.],
            stride: 3,
        };
        let z = [0., 1., 1.];
        assert_eq!(line.grade(&z), 1.);
        assert_eq!(line.step(&z, [true, true], 5.), 0.2);
        assert_eq!(line.step(&z, [false, true], 5.), 0.);
        assert!(!line.no_worse(&z, &[0., 0., 1.], 1., 0.01));
        assert!(line.no_worse(&[0., f64::NAN, 0.], &[0., f64::INFINITY, 0.], 0., 0.));
    }

    #[test]
    fn curves_stop_after_one_lift_and_envelopes_keep_the_last_fit() {
        let run =
            |curve, threshold| refine(0, curve, |&round| Ok::<_, ()>((round + 1, round + 1 >= threshold))).unwrap();
        assert_eq!(run(true, 10), 1);
        assert_eq!(run(false, 3), 3);
        assert_eq!(run(false, 10), 4);
    }

    #[test]
    fn equal_nan_and_signed_infinity() {
        let v = [0.02, f64::NAN, f64::INFINITY];
        assert!(converged(&v, &[0., f64::NAN, f64::INFINITY]));
        assert!(!converged(&v, &[0., f64::NAN, f64::NEG_INFINITY]));
        assert!(!converged(&[0.02001], &[0.]));
    }
}
