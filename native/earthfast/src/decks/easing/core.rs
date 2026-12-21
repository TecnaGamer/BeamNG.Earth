//! Deck height easing in metres. All interpolation uses dm's unfused NumPy algorithm.
//! Keep the map stations distinct from the 1 m grid. A narrow peak can fall between two grid samples.
use crate::{dm::interp, levels::np_sum};

pub struct Settings {
    pub grade: f64,
    pub ease: f64,
    pub end_grade: f64,
    pub clear: f64,
}

pub const LENGTH: &str = "fp and xp are not of the same length.";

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

/// Two one-sided passes. Reuse the backward pass buffer on subsequent iterations.
pub fn tents(s: impl Fn(usize) -> f64, f: &mut [f64], b: &mut Vec<f64>, grade: f64) {
    b.clear();
    b.extend_from_slice(f);
    let n = f.len();
    for i in 1..n {
        let c = f[i - 1] - grade * (s(i) - s(i - 1));
        if c > f[i] {
            f[i] = c;
        }
    }
    for i in (0..n.saturating_sub(1)).rev() {
        let c = b[i + 1] - grade * (s(i + 1) - s(i));
        if c > b[i] {
            b[i] = c;
        }
    }
    // Preserve the original deck_tents tie rule and NaNs.
    for (x, &y) in f.iter_mut().zip(b.iter()) {
        if !(*x >= y || x.is_nan()) {
            *x = y;
        }
    }
}

struct BoxFilter {
    kernel: f64,
    terms: Vec<f64>,
    padded: Vec<f64>,
}

impl BoxFilter {
    fn new(r: usize) -> Self {
        let count = 2 * r + 1;
        Self {
            kernel: 1. / count as f64,
            terms: vec![0.; count],
            padded: vec![],
        }
    }

    /// A single row of products suffices for dnp.convolve. A sliding sum has different rounding.
    fn apply(&mut self, z: &[f64], reflect: bool, out: &mut [f64]) {
        let r = self.terms.len() / 2;
        let last = z.len() - 1;
        self.padded.clear();
        self.padded
            .extend((1..=r).rev().map(|i| if reflect { 2. * z[0] - z[i] } else { z[0] }));
        self.padded.extend_from_slice(z);
        self.padded
            .extend((1..=r).map(|i| if reflect { 2. * z[last] - z[last - i] } else { z[last] }));
        for (window, dst) in self.padded.windows(self.terms.len()).zip(out) {
            for (v, x) in self.terms.iter_mut().zip(window) {
                *v = x * self.kernel;
            }
            *dst = 0. + np_sum(&self.terms);
        }
    }
}

fn grid(n: usize, step: f64) -> Result<Vec<f64>, &'static str> {
    let mut g = Vec::new();
    g.try_reserve_exact(n).map_err(|_| "Maximum allowed size exceeded")?;
    g.extend((0..n).map(|i| i as f64 * step));
    Ok(g)
}

/// Interpolate onto a unit-spaced grid, reflect ends, and correct both end heights linearly.
pub fn ease(s: &[f64], z: &[f64], span: usize) -> Result<Option<Vec<f64>>, &'static str> {
    let length = *s.last().unwrap_or(&0.);
    if length < 2. * span as f64 {
        return Ok(None);
    }
    if !length.is_finite() {
        return Err("arange: cannot compute length");
    }
    if s.len() != z.len() {
        return Err(LENGTH);
    }
    let n = (length + 1e-9).ceil() as usize;
    let g = grid(n, 1.)?;
    let zg = interp(&g, s, z, None, None);
    let mut sm = vec![0.; n];
    BoxFilter::new(span / 2).apply(&zg, true, &mut sm);
    let c = zg[0] - sm[0];
    let slope = (zg[n - 1] - sm[n - 1]) - c;
    for (v, at) in sm.iter_mut().zip(&g) {
        *v = *v + c + slope * at / length;
    }
    let mut out = interp(s, &g, &sm, None, None);
    out[0] = z[0];
    out[z.len() - 1] = z[z.len() - 1];
    Ok(Some(out))
}

impl Settings {
    // Landing grade is bounded near each abutment, without dipping under the actual terrain.
    fn bound(&self, at: &[f64], levels: &mut [f64], z: &[f64], length: f64) {
        let threshold = self.ease / 2. - 1e-8;
        for (&d0, y) in at.iter().zip(levels) {
            let d1 = length - d0;
            let a = if d0 < threshold {
                z[0] + self.end_grade * d0
            } else {
                f64::INFINITY
            };
            let b = if d1 < threshold {
                z[z.len() - 1] + self.end_grade * d1
            } else {
                f64::INFINITY
            };
            *y = maximum(minimum(*y, minimum(a, b)), *y - self.clear);
        }
    }
}

fn bracket(g: &[f64], at: f64) -> [usize; 2] {
    let hi = g.partition_point(|&v| v < at || at.is_nan()).min(g.len() - 1);
    let left = hi.saturating_sub(1);
    [
        if (g[hi] - at).abs() < 1e-9 { hi } else { left },
        if (g[left] - at).abs() < 1e-9 { left } else { hi },
    ]
}

fn scatter(grid: &mut [f64], idx: &[[usize; 2]], src: &[f64]) {
    // Match the two np.maximum.at calls in order, including repeated indices.
    for side in 0..2 {
        for (b, &x) in idx.iter().zip(src) {
            grid[b[side]] = maximum(grid[b[side]], x);
        }
    }
}

pub fn lift(
    s: &[f64],
    mut z: Vec<f64>,
    mut floor: Vec<f64>,
    iters: usize,
    cfg: &Settings,
) -> Result<Vec<f64>, &'static str> {
    let n = z.len();
    let length = *s.last().unwrap_or(&0.);
    if n < 3 || length <= 0. {
        if n > 2 && floor.len() != n {
            return Err(LENGTH);
        }
        for i in 1..n.saturating_sub(1) {
            z[i] = maximum(z[i], floor[i]);
        }
        return Ok(z);
    }
    if length.is_nan() {
        return Err("cannot convert float NaN to integer");
    }
    if !length.is_finite() {
        return Err("cannot convert float infinity to integer");
    }
    if s.len() != n || floor.len() != n {
        return Err(LENGTH);
    }

    // np.linspace(0, length, count + 1), including both ends exactly.
    let count = ((length - 1e-9).ceil() as usize).max(1);
    let mut g = grid(count.saturating_add(1), length / count as f64)?;
    g[count] = length;
    let zg = interp(&g, s, &z, None, None);
    let mut fg = interp(&g, s, &floor, None, None);
    cfg.bound(&g, &mut fg, &z, length);
    cfg.bound(s, &mut floor, &z, length);
    if (1..count).any(|i| fg[i] > zg[i] + 0.01) || (1..n - 1).any(|i| floor[i] > z[i] + 0.01) {
        let source = &s[1..n - 1];
        let idx: Vec<_> = source.iter().map(|&x| bracket(&g, x)).collect();
        let mut want: Vec<_> = fg.iter().zip(&zg).map(|(f, z)| maximum(f - z, 0.)).collect();
        let mut short: Vec<_> = (1..n - 1).map(|i| maximum(floor[i] - z[i], 0.)).collect();
        scatter(&mut want, &idx, &short);

        let mut filter = BoxFilter::new((cfg.ease / 2.).floor() as usize);
        let mut addition = vec![0.; g.len()];
        let mut scratch = Vec::new();
        let mut back = Vec::new();
        for _ in 0..iters {
            scratch.clone_from(&want);
            scratch[0] = f64::NEG_INFINITY;
            scratch[count] = f64::NEG_INFINITY;
            tents(|i| g[i], &mut scratch, &mut back, cfg.grade);
            for x in &mut scratch {
                *x = maximum(*x, 0.);
            }
            filter.apply(&scratch, false, &mut addition);
            addition[0] = 0.;
            addition[count] = 0.;

            // Reuse scratch as the grid increase. Compare at the source vertices too.
            let mut worst = 0.;
            scratch[0] = 0.;
            scratch[count] = 0.;
            for i in 1..count {
                scratch[i] = maximum(fg[i] - (zg[i] + addition[i]), 0.);
                worst = maximum(worst, scratch[i]);
            }
            let mut source_worst = 0.;
            for (i, dz) in interp(source, &g, &addition, None, None).into_iter().enumerate() {
                short[i] = maximum(floor[i + 1] - z[i + 1] - dz, 0.);
                source_worst = maximum(source_worst, short[i]);
            }
            if source_worst > worst {
                worst = source_worst;
            }
            if worst <= 0.01 {
                break;
            }
            scatter(&mut scratch, &idx, &short);
            for (v, d) in want.iter_mut().zip(&scratch) {
                *v += d;
            }
        }
        // Interpolate only the lift so the solved heights retain mapped peaks.
        let added = interp(s, &g, &addition, None, None);
        for i in 1..n - 1 {
            z[i] += added[i];
        }
    }
    let at_source = interp(s, &g, &fg, None, None);
    for i in 1..n - 1 {
        z[i] = maximum(z[i], maximum(floor[i], at_source[i]));
    }
    Ok(z)
}

pub fn no_sag(s: &[f64], z: &[f64], f32_x: bool, f32_y: bool) -> Result<Vec<f64>, &'static str> {
    // Hull membership was decided by NumPy scalars before dnp.interp promoted
    // the samples. Round each difference in the input precision, then multiply
    // in the common precision. A near-collinear point may otherwise change sides.
    let diff = |a: f64, b: f64, single: bool| {
        if single {
            ((a as f32) - (b as f32)) as f64
        } else {
            a - b
        }
    };
    let cross = |x1: f64, y1: f64, x2: f64, y2: f64, a: f64, b: f64| {
        let u = diff(x2, x1, f32_x) * diff(b, y1, f32_y);
        let v = diff(y2, y1, f32_y) * diff(a, x1, f32_x);
        if f32_x && f32_y {
            (u as f32 - v as f32) as f64
        } else {
            u - v
        }
    };
    let (mut x, mut y) = (Vec::new(), Vec::new());
    for (&a, &b) in s.iter().zip(z) {
        while x.len() >= 2 {
            let i = x.len() - 2;
            if cross(x[i], y[i], x[i + 1], y[i + 1], a, b) >= 0. {
                x.pop();
                y.pop();
            } else {
                break;
            }
        }
        x.push(a);
        y.push(b);
    }
    if x.is_empty() {
        return Err("not enough values to unpack (expected 2, got 0)");
    }
    Ok(interp(s, &x, &y, None, None))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn config() -> Settings {
        Settings {
            grade: 0.03,
            ease: 40.,
            end_grade: 0.01,
            clear: 0.05,
        }
    }

    #[test]
    fn mapped_peak_survives_grid() {
        let s = [0., 50., 100., 180., 190., 200.5];
        let mut f = vec![-1.; s.len()];
        f[3] = 0.1;
        let y = lift(&s, vec![0.; s.len()], f, 8, &config()).unwrap();
        assert!(y[3] >= 0.1 && y[4] > 0.);
        assert_eq!((y[0], y[5]), (0., 0.));
    }

    #[test]
    fn short_and_degenerate_parts() {
        assert_eq!(ease(&[0., 3., 4.], &[0.; 3], 24).unwrap(), None);
        let out = lift(&[0.; 3], vec![1.; 3], vec![5.; 3], 8, &config()).unwrap();
        assert_eq!(out, [1., 5., 1.]);
    }

    #[test]
    fn chord_removes_sag() {
        assert_eq!(
            no_sag(&[0., 1., 2., 3.], &[1., 0., 3., 2.], false, false).unwrap(),
            [1., 2., 3., 2.]
        );
        assert!(no_sag(&[], &[], false, false).is_err());
    }

    #[test]
    fn tents_from_either_end() {
        let mut f = [5., 0., 0., 6.];
        tents(|i| i as f64, &mut f, &mut vec![], 1.);
        assert_eq!(f, [5., 4., 5., 6.]);
    }
}
