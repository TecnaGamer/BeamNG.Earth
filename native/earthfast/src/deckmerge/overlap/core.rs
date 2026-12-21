//! Bridge lift, abutment constraints and point-reflected Gaussian smoothing.
//! Preserve the order of NumPy's operations, including the reduction tree in dnp.convolve.
use crate::{dm::Dm, levels::np_sum};

// NumPy's ufunc loops preserve the first NaN and select the second operand on a tie.
fn maximum(a: f64, b: f64) -> f64 {
    if a > b || a.is_nan() {
        a
    } else {
        b
    }
}
fn minimum(a: f64, b: f64) -> f64 {
    if a < b || a.is_nan() {
        a
    } else {
        b
    }
}

/// A source contributes grade * distance + curvature * distance² below its height.
/// Stream one source at a time into the result instead of materializing 512 x N matrices.
pub fn envelope(s: &[f64], g: &[f64], grade: f64, curve: f64) -> Vec<f64> {
    let mut out = vec![f64::NEG_INFINITY; s.len()];
    let finite = grade.is_finite() && curve.is_finite() && s.iter().all(|v| v.is_finite() && v.abs() < f64::MAX / 2.);
    for (&start, &height) in s.iter().zip(g) {
        // A lift uses -inf for untouched samples. These cannot affect any ordinate.
        if finite && height == f64::NEG_INFINITY && grade >= 0. && curve >= 0. {
            continue;
        }
        for (dst, &at) in out.iter_mut().zip(s) {
            let d = (at - start).abs();
            *dst = maximum(*dst, height - grade * d - curve * d * d);
        }
    }
    out
}

// Kernel weights and window products are contiguous. NumPy reduces the entire
// vector pairwise, even when it is longer than the default ufunc buffer.
fn sum(xs: &[f64]) -> f64 {
    0. + np_sum(xs)
}

pub fn smooth(z: &[f64], step: f64, sigma: f64, radius: usize) -> Vec<f64> {
    let n = z.len();
    let r = radius.min(n.saturating_sub(1));
    if r == 0 {
        return z.to_vec();
    }
    let mut k: Vec<_> = (-(r as isize)..=r as isize)
        .map(|j| (-0.5 * (j as f64 * step / sigma).sq()).dexp())
        .collect();
    let scale = sum(&k);
    for v in &mut k {
        *v /= scale;
    }
    let mut pad = Vec::with_capacity(n + 2 * r);
    pad.extend((1..=r).rev().map(|j| 2. * z[0] - z[j]));
    pad.extend_from_slice(z);
    pad.extend((1..=r).map(|j| 2. * z[n - 1] - z[n - 1 - j]));
    let mut terms = vec![0.; k.len()];
    let mut out = z.to_vec();
    for (i, y) in out.iter_mut().enumerate().take(n - 1).skip(1) {
        for ((t, a), b) in terms.iter_mut().zip(&pad[i..]).zip(k.iter().rev()) {
            *t = a * b;
        }
        *y = sum(&terms);
    }
    out
}

pub struct Part {
    pub a: usize,
    pub b: usize,
    pub s: Vec<f64>,
    pub step: f64,
    pub f32_line: bool,
    pub lo: [f64; 2],
    pub hi: [f64; 2],
}

impl Part {
    pub fn shares_end(&self, other: &Part) -> bool {
        self.a == other.a || self.a == other.b || self.b == other.a || self.b == other.b
    }

    pub fn nearby(&self, other: &Part) -> bool {
        !(0..2).any(|k| self.hi[k] < other.lo[k] - 30. || other.hi[k] < self.lo[k] - 30.)
    }

    // Each reachable abutment caps the lift across the whole chain, including past a joint.
    pub fn bound(&self, reach: &mut [f64], d: &[f64], zend: f64, grade: f64) {
        let end = self.s[self.s.len() - 1];
        for (dst, &at) in reach.iter_mut().zip(&self.s) {
            *dst = minimum(*dst, zend + grade * minimum(d[self.a] + at, d[self.b] + (end - at)));
        }
    }

    /// A rise limit is measured from the original profile so it cannot creep up over rounds.
    /// Fade it to zero at a shared joint where this part must meet its neighbour.
    pub fn caps(&self, floor: &[f64], ends: &[bool], grade: f64) -> (Vec<f64>, Option<Vec<f64>>) {
        let n = self.s.len();
        let length = self.s[n - 1];
        let mut rise = vec![f64::INFINITY; n];
        let mut joint = vec![f64::INFINITY; n];
        for i in 0..n {
            for (node, d, at) in [(self.a, self.s[i], 0), (self.b, length - self.s[i], n - 1)] {
                if ends[node] {
                    rise[i] = minimum(rise[i], floor[at] + grade * d);
                } else {
                    joint[i] = minimum(joint[i], d);
                }
            }
        }
        let fade = joint.iter().any(|v| v.is_finite()) && rise.iter().any(|v| v.is_finite());
        for (v, &base) in rise.iter_mut().zip(floor) {
            *v = maximum(base, *v);
        }
        if fade {
            for v in &mut joint {
                *v = (*v / maximum(length, 1e-6)).clamp(0., 1.);
            }
        }
        (rise, fade.then_some(joint))
    }

    #[allow(clippy::too_many_arguments)]
    pub fn update(
        &self,
        z: &mut [f64],
        acc: &[f64],
        cnt: &[f64],
        up: &[f64],
        reach: &[f64],
        ends: &[bool],
        grade: f64,
        caps: &(Vec<f64>, Option<Vec<f64>>),
    ) {
        let last = z.len() - 1;
        let (start, end) = (z[0], z[last]);
        let mut lifted = Vec::new();
        for (i, v) in z.iter_mut().enumerate() {
            let mean = if cnt[i] > 0. { (*v + acc[i]) / (1. + cnt[i]) } else { *v };
            let h = maximum(mean, *v + up[i]);
            if h > *v + 1e-6 {
                if lifted.is_empty() {
                    lifted.resize(self.s.len(), f64::NEG_INFINITY);
                }
                lifted[i] = h;
            }
            *v = h;
        }
        // A lift must taper away at the maximum grade even where the parts diverge.
        if !lifted.is_empty() {
            for (v, raised) in z.iter_mut().zip(envelope(&self.s, &lifted, grade, 0.)) {
                *v = maximum(*v, raised);
            }
        }
        for (i, v) in z.iter_mut().enumerate() {
            let mut c = minimum(*v, caps.0[i]);
            if let Some(w) = &caps.1 {
                c = w[i] * c + (1. - w[i]) * *v;
            }
            *v = minimum(c, reach[i]);
        }
        if ends[self.a] {
            z[0] = start;
        }
        if ends[self.b] {
            z[last] = end;
        }
    }
}

pub fn floor(z: &mut [f64], base: &[f64]) {
    for (v, &b) in z.iter_mut().zip(base) {
        *v = maximum(*v, b);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn full_width_gaussian_reduction() {
        let mut terms = vec![1.; 8193];
        terms[0] = 1e18;
        terms[8192] = -1e18;
        assert_eq!(sum(&terms), 7936.); // NumPy contiguous sum. Splitting at 8192 gives 8064.
    }
    #[test]
    fn reflected_line_keeps_endpoints() {
        let z = [-0.0, 2., 4., 6., 8.];
        let out = smooth(&z, 3., 20., 20);
        assert_eq!(out[0].to_bits(), z[0].to_bits());
        assert_eq!(out[4], z[4]);
        assert!((out[2] - 4.).abs() < 1e-14);
    }
    #[test]
    fn sparse_lift_with_curvature() {
        let g = [f64::NEG_INFINITY, 7., f64::NEG_INFINITY];
        assert_eq!(envelope(&[0., 2., 5.], &g, 0.5, 0.25), [5., 7., 3.25]);
    }
    #[test]
    fn bound_from_both_directions() {
        let line = Part {
            a: 0,
            b: 1,
            s: vec![0., 3., 8.],
            step: 4.,
            f32_line: false,
            lo: [0.; 2],
            hi: [8.; 2],
        };
        let mut reach = [f64::INFINITY; 3];
        line.bound(&mut reach, &[1., 0.], 2., 0.5);
        assert_eq!(reach, [2.5, 4., 2.]);
        assert!(line.caps(&reach, &[true, false], 0.5).1.is_some());
    }
}
