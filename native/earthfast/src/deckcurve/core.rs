//! Vertical bridge profiles. Try a low chord first, then choose between smoothed,
//! grade-limited clearance profiles. The order of candidate curves breaks ties.
use crate::levels::np_sum;

pub const EMPTY: &str = "zero-size array to reduction operation maximum which has no identity";
pub const INFINITE: &str = "cannot convert float infinity to integer";

#[derive(Clone, Copy)]
pub struct Ends {
    pub z0: f64,
    pub zl: f64,
    pub g0: f64,
    pub gl: f64,
}
pub struct Settings {
    pub shelf: f64,
    pub tol: f64,
    pub kink: f64,
    pub design: f64,
    pub min: f64,
    pub k_min: f64,
    pub k: f64,
    pub over: f64,
    pub grade: f64,
    pub rungs: Vec<f64>,
}

fn max(a: f64, b: f64) -> f64 {
    if a.is_nan() || a > b {
        a
    } else {
        b
    }
}
fn min(a: f64, b: f64) -> f64 {
    if a.is_nan() || a < b {
        a
    } else {
        b
    }
}
fn peak(x: &[f64]) -> f64 {
    x.iter().copied().fold(f64::NEG_INFINITY, max)
}
fn shortage(want: &[f64], z: &[f64]) -> f64 {
    want.iter()
        .zip(z)
        .map(|(h, y)| h - y)
        .fold(f64::NEG_INFINITY, max)
}

/// A ground shelf contiguous with an abutment need only clear the actual ground.
/// Do not discard the requirements when the whole bridge lies on the shelf.
pub fn chord(
    s: &[f64],
    g: &[f64],
    need: &[f64],
    e: Ends,
    grade: f64,
    cap: Option<&[f64]>,
    cfg: &Settings,
) -> Option<Vec<f64>> {
    let length = *s.last()?;
    let delta = e.zl - e.z0;
    let slope = delta / length;
    if length <= 0. || slope.abs() > grade {
        return None;
    }
    let n = s.len();
    let mut line = Vec::with_capacity(n);
    let mut p = Vec::with_capacity(n);
    let (mut first, mut last) = (n, 0);
    for (i, &at) in s.iter().enumerate() {
        let t = at / length;
        let h = e.z0 + delta * t;
        line.push(h);
        p.push(4. * t * (1. - t));
        if !(g[i] >= h - cfg.shelf) {
            first = first.min(i);
            last = i;
        }
    }
    let mut any = false;
    let mut high = f64::NEG_INFINITY;
    for i in 0..n {
        let shelf = first < n && (i < first || i > last);
        let req = if shelf {
            f64::NEG_INFINITY
        } else {
            need[i] - cfg.tol - line[i]
        };
        let short = max(req, g[i] - line[i]);
        if p[i] > 1e-6 {
            any |= short > 0.;
            high = max(high, short / p[i]);
        } else if short > 1e-6 {
            return None;
        }
    }
    let h = if any { high } else { 0. };
    let rise = 4. * h / length;
    if (slope + rise - e.g0).abs() > cfg.kink
        || (slope - rise - e.gl).abs() > cfg.kink
        || rise > cfg.kink
        || slope.abs() + rise > grade
    {
        return None;
    }
    for i in 0..n {
        line[i] += h * p[i];
        if cap.is_some_and(|c| !(line[i] <= c[i] + 1e-6)) {
            return None;
        }
    }
    Some(line)
}

pub struct Trial<'a> {
    pub s: &'a [f64],
    pub want: &'a [f64],
    pub cap: &'a [f64],
    pub ends: Ends,
    pub step: f64,
    pub length: f64,
    pub settings: &'a Settings,
}

#[derive(Default)]
struct Workspace {
    raised: Vec<f64>,
    hull: Vec<f64>,
    padded: Vec<f64>,
}

impl Trial<'_> {
    /// Fuse the left and right deck_tents passes with endpoint assignment and
    /// capping. Carry the uncapped rightward source, since the cap is applied
    /// only after the highest feasible slope from either side has been found.
    fn hull(&self, raised: &[f64], hull: &mut [f64]) -> Result<f64, &'static str> {
        let s = self.s;
        if s.len() < 2 {
            return Err(EMPTY);
        }
        let last = s.len() - 1;
        let cfg = self.settings;
        let e = self.ends;
        let point = |i: usize| {
            if i == 0 {
                e.z0
            } else if i == last {
                e.zl
            } else {
                self.want[i] + raised[i]
            }
        };
        hull[0] = e.z0;
        for i in 1..=last {
            let v = point(i);
            let bound = hull[i - 1] - cfg.design * (s[i] - s[i - 1]);
            hull[i] = if bound > v { bound } else { v };
        }
        let mut back = e.zl;
        for i in (0..=last).rev() {
            if i < last {
                let bound = back - cfg.design * (s[i + 1] - s[i]);
                let v = point(i);
                back = if bound > v { bound } else { v };
            }
            let f = hull[i];
            hull[i] = min(if f >= back || f.is_nan() { f } else { back }, self.cap[i]);
        }
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        let (mut start, mut end) = (0., 0.);
        for i in 1..=last {
            let grade = (hull[i] - hull[i - 1]) / max(s[i] - s[i - 1], 1e-9);
            hi = max(hi, grade);
            lo = min(lo, grade);
            if i == 1 {
                start = grade;
            }
            end = grade;
        }
        let mut change = hi - lo;
        for d in [(start - e.g0).abs(), (end - e.gl).abs()] {
            if d > change {
                change = d;
            }
        }
        Ok(change)
    }

    fn attempt(&self, k: f64, iters: usize, w: &mut Workspace) -> Result<Vec<f64>, &'static str> {
        let n = self.s.len();
        let e = self.ends;
        let cfg = self.settings;
        let mut z = self.want.to_vec();
        w.raised.clear();
        w.raised.resize(n, 0.);
        w.hull.resize(n, 0.);
        for _ in 0..iters {
            let change = self.hull(&w.raised, &mut w.hull)?;
            let lo = cfg.min.max(cfg.k_min * change);
            let hi = cfg.min.max(0.8 * self.length);
            let width = min(max(k * change, lo), hi);
            let count = (width / self.step).round_ties_even();
            if count.is_nan() {
                return Err("cannot convert float NaN to integer");
            }
            if count.is_infinite() {
                return Err(INFINITE);
            }
            let count = (count as usize) | 1;
            let r = count / 2;
            if r == 0 {
                z.copy_from_slice(&w.hull);
            } else {
                // Every coefficient is identical. Scale each padded sample once,
                // then sum overlapping windows in dnp.convolve's pairwise order.
                // A running sum would change the last bits.
                w.padded.clear();
                w.padded
                    .try_reserve(n.saturating_add(count - 1))
                    .map_err(|_| "Maximum allowed size exceeded")?;
                w.padded
                    .extend((1..=r).rev().map(|j| e.z0 - e.g0 * self.step * j as f64));
                w.padded.extend_from_slice(&w.hull);
                w.padded
                    .extend((1..=r).map(|j| e.zl + e.gl * self.step * j as f64));
                let scale = 1. / count as f64;
                for sample in &mut w.padded {
                    *sample *= scale;
                }
                for (dst, window) in z.iter_mut().zip(w.padded.windows(count)) {
                    *dst = 0. + np_sum(window);
                }
            }
            let start = e.z0 - z[0];
            let correction = (e.zl - z[n - 1]) - start;
            let span = max(self.length, 1e-9);
            let mut short = 0.;
            for i in 0..n {
                z[i] = z[i] + start + correction * (self.s[i] / span);
                if i != 0 && i + 1 < n {
                    let gap = self.want[i] - z[i];
                    short = max(short, gap);
                    w.raised[i] += max(gap, 0.);
                }
            }
            if short <= 0.02 {
                break;
            }
        }
        Ok(z)
    }

    pub fn single(&self, k: f64, iters: usize) -> Result<Vec<f64>, &'static str> {
        self.attempt(k, iters, &mut Workspace::default())
    }

    fn steepness(&self, z: &[f64]) -> Result<f64, &'static str> {
        if z.len() < 2 {
            return Err(EMPTY);
        }
        Ok((1..z.len())
            .map(|i| ((z[i] - z[i - 1]) / max(self.s[i] - self.s[i - 1], 1e-9)).abs())
            .fold(0., max))
    }

    fn select(
        &self,
        iters: usize,
        crest: Option<f64>,
    ) -> Result<(Vec<f64>, Option<f64>), &'static str> {
        let mut w = Workspace::default();
        let top = peak(self.want);
        let mut best = None;
        for factor in [1., 0.5, 0.25, 0.12] {
            let z = self.attempt(self.settings.k * factor, iters, &mut w)?;
            let gap = shortage(self.want, &z);
            // Prefer a profile meeting clearance within 5 cm. Among those
            // choose the smallest overshoot, otherwise the least shortfall.
            let key = if gap <= 0.05 {
                (false, peak(&z) - top)
            } else {
                (true, gap)
            };
            if best.as_ref().is_none_or(|(prev, _)| key < *prev) {
                best = Some((key, z));
            }
        }
        let (key, base) = best.expect("five trials");
        if let Some(radius) = crest.filter(|r| r.is_finite()) {
            let height = peak(&base);
            let steep = if base.len() > 1 {
                self.steepness(&base)?
            } else {
                0.
            };
            for &f in &self.settings.rungs {
                let k = radius * f;
                if k <= self.settings.k {
                    continue;
                }
                let z = self.attempt(k, iters, &mut w)?;
                let gap = shortage(self.want, &z);
                if (gap <= 0.05 || (key.0 && gap <= key.1))
                    && peak(&z) <= height + self.settings.over
                    && self.steepness(&z)? <= steep + self.settings.grade
                {
                    return Ok((z, Some(k)));
                }
            }
        }
        Ok((base, None))
    }
}

pub struct Profile {
    pub z: Vec<f64>,
    pub floor: Option<Vec<f64>>,
    pub chosen: Option<f64>,
}

#[allow(clippy::too_many_arguments)]
pub fn profile(
    s: &[f64],
    g: &[f64],
    mut req: Vec<f64>,
    e: Ends,
    grade: f64,
    lift: f64,
    iters: usize,
    cap: Option<&[f64]>,
    crest: Option<f64>,
    settings: &Settings,
) -> Result<Profile, &'static str> {
    let n = s.len();
    let length = s[n - 1];
    let mut floor = Vec::with_capacity(n);
    let mut ceiling = Vec::with_capacity(n);
    let mut need = Vec::with_capacity(n);
    for i in 0..n {
        floor.push(g[i] + lift);
        req[i] = max(req[i], floor[i]);
        let bound = min(e.z0 + grade * s[i], e.zl + grade * (length - s[i]));
        ceiling.push(min(bound, cap.map_or(f64::INFINITY, |v| v[i])));
        need.push(req[i] - lift);
    }
    if let Some(z) = chord(s, g, &need, e, grade, Some(&ceiling), settings) {
        return Ok(Profile {
            z,
            floor: None,
            chosen: None,
        });
    }
    drop(need);
    for i in 0..n {
        let line = e.z0 + (e.zl - e.z0) * s[i] / max(length, 1e-9);
        req[i] = min(max(req[i], line), ceiling[i]);
    }
    req[0] = e.z0;
    req[n - 1] = e.zl;
    let step = length / (n - 1).max(1) as f64;
    let trial = Trial {
        s,
        want: &req,
        cap: &ceiling,
        ends: e,
        step,
        length,
        settings,
    };
    let (z, chosen) = trial.select(iters, crest)?;
    Ok(Profile {
        z,
        floor: Some(floor),
        chosen,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn cfg() -> Settings {
        Settings {
            shelf: 1.,
            tol: 0.35,
            kink: 0.02,
            design: 0.05,
            min: 16.,
            k_min: 260.,
            k: 1500.,
            over: 0.25,
            grade: 0.0025,
            rungs: vec![1., 0.5],
        }
    }
    fn flat() -> Ends {
        Ends {
            z0: 10.,
            zl: 10.,
            g0: 0.,
            gl: 0.,
        }
    }
    #[test]
    fn flat_chord_and_upper_cap() {
        let s = [0., 50., 100.];
        let g = [10., 10., 10.];
        assert_eq!(
            chord(&s, &g, &g, flat(), 0.1, None, &cfg()),
            Some(vec![10.; 3])
        );
        assert!(chord(&s, &g, &g, flat(), 0.1, Some(&[10., 9., 10.]), &cfg()).is_none());
    }
    #[test]
    fn zero_spacing_reports_overflow() {
        assert_eq!(
            profile(
                &[0.; 3],
                &[1.; 3],
                vec![1.; 3],
                flat(),
                0.1,
                0.05,
                1,
                None,
                None,
                &cfg()
            )
            .err(),
            Some(INFINITE)
        );
    }
    #[test]
    fn crest_respects_approaches() {
        let s: Vec<_> = (0..=225).map(|j| j as f64 * 4.).collect();
        let req = s
            .iter()
            .map(|&v| if (v - 450.).abs() < 8. { 16. } else { 10. })
            .collect();
        let p = profile(
            &s,
            &vec![10.; s.len()],
            req,
            flat(),
            0.1,
            0.05,
            20,
            None,
            Some(9390.),
            &cfg(),
        )
        .unwrap();
        assert!(p.floor.is_some());
        assert!((p.z[0] - 10.).abs() < 1e-8 && (p.z[225] - 10.).abs() < 1e-8);
        assert!(p.z[112] > 15.9);
    }
}
