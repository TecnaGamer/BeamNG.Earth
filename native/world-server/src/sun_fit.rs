//! Terrain shadow march and coarse-to-fine sun search. A worker can yield
//! between batches or elevations without leaving a native call in progress.
pub const FACTORS: (usize, usize) = (4, 2);
pub const MIN_EL: f64 = 25.;
pub const MAX_EL: f64 = 80.;

pub fn angles(previous: Option<(f64, f64)>) -> (Vec<f64>, Vec<f64>) {
    if let Some((az, el)) = previous {
        // The coarse range is a multiple of 2.5 degrees. Walk the refined
        // range from its clipped lower bound, inclusive at both ends.
        let start = MIN_EL.max(el - 5.);
        let end = MAX_EL.min(el + 5.);
        let azs = (-5..=5)
            .map(|j| (az + 2. * j as f64).rem_euclid(360.))
            .collect();
        let els = (0..=10)
            .map(|j| start + j as f64)
            .take_while(|&v| v <= end)
            .collect();
        (azs, els)
    } else {
        (
            (0..72).map(|i| i as f64 * 5.).collect(),
            (0..=22).map(|i| MIN_EL + 2.5 * i as f64).collect(),
        )
    }
}

/// As in the flattened argmax, ties keep the first position, including NaNs.
pub fn winner(scores: impl Iterator<Item = (f64, f64)>) -> Option<usize> {
    let mut best = None;
    for (i, (r, m)) in scores.enumerate() {
        let score = r + 0.5 * m;
        if score.is_nan() {
            return Some(i);
        }
        if best.is_none_or(|(_, v)| score > v) {
            best = Some((i, score))
        }
    }
    best.map(|(i, _)| i)
}

pub fn march_limit(high: f64, low: f64, elevation: f64) -> Option<f64> {
    let tan = libm::tan(elevation.to_radians());
    (tan != 0.).then(|| (high - low) / tan + 1.)
}

pub struct Horizon {
    shape: (usize, usize),
    res: f64,
    pad: usize,
    n: usize,
    sin: f64,
    cos: f64,
    stop: f64,
    growth: f64,
    batch: usize,
    d: f64,
    steps: Vec<[f64; 5]>,
    best: Vec<f32>,
}

impl Horizon {
    pub fn new(
        shape: (usize, usize),
        res: f64,
        pad: usize,
        n: usize,
        az: f64,
        stop: f64,
        growth: f64,
        batch: usize,
    ) -> Result<Self, &'static str> {
        if res <= 0.
            || !res.is_finite()
            || pad
                .checked_add(n)
                .is_none_or(|e| e > shape.0 || e > shape.1)
            || batch == 0
            || n.checked_mul(n).is_none()
        {
            return Err("horizon: invalid geometry or batch size");
        }
        let angle = az.to_radians();
        Ok(Self {
            shape,
            res,
            pad,
            n,
            sin: libm::sin(angle),
            cos: libm::cos(angle),
            stop: stop.min((pad as f64 - 1.5) * res),
            growth,
            batch,
            d: res,
            steps: Vec::new(),
            best: vec![-1e9; n * n],
        })
    }
    pub fn pending(&self) -> bool {
        self.d <= self.stop
    }
    pub fn advance(&mut self, hp: &[f32], shape: (usize, usize)) -> Result<(), &'static str> {
        if shape != self.shape || shape.0.checked_mul(shape.1) != Some(hp.len()) {
            return Err("horizon: padded grid changed during march");
        }
        let (h, w) = shape;
        self.steps.clear();
        while self.pending() && self.steps.len() < self.batch {
            let d = self.d;
            let (dy, dx) = (-self.cos * d / self.res, self.sin * d / self.res);
            let (iy, ix) = (dy.floor(), dx.floor());
            let y = self.pad as i64 + iy as i64;
            let x = self.pad as i64 + ix as i64;
            if x < 0
                || y < 0
                || (x as usize).saturating_add(self.n) >= w
                || (y as usize).saturating_add(self.n) >= h
            {
                return Err("horizon: sample outside padded grid");
            }
            self.steps.push([iy, ix, dy - iy, dx - ix, d]);
            self.d = (d + self.res).max(d * self.growth);
        }
        apply_horizon(hp, w, &mut self.best, self.n, self.pad, &self.steps);
        Ok(())
    }
    pub fn finish(self) -> (usize, Vec<f32>) {
        (self.n, self.best)
    }
}

pub(crate) fn apply_horizon(
    hp: &[f32],
    w: usize,
    b: &mut [f32],
    n: usize,
    p: usize,
    steps: &[[f64; 5]],
) {
    for &[iy, ix, fy, fx, d] in steps {
        let (wx0, wx1, wy0, wy1) = ((1.0 - fx) as f32, fx as f32, (1.0 - fy) as f32, fy as f32);
        let df = d as f32;
        let r0 = (p as i64 + iy as i64) as usize;
        let c0 = (p as i64 + ix as i64) as usize;
        for r in 0..n {
            let top_row = &hp[(r0 + r) * w + c0..(r0 + r) * w + c0 + n + 1];
            let bot_row = &hp[(r0 + r + 1) * w + c0..(r0 + r + 1) * w + c0 + n + 1];
            let h0_row = &hp[(p + r) * w + p..(p + r) * w + p + n];
            let b_row = &mut b[r * n..(r + 1) * n];
            for c in 0..n {
                let top = top_row[c] * wx0 + top_row[c + 1] * wx1;
                let bot = bot_row[c] * wx0 + bot_row[c + 1] * wx1;
                let hs = top * wy0 + bot * wy1;
                let v = (hs - h0_row[c]) / df;
                if v > b_row[c] {
                    b_row[c] = v;
                }
            }
        }
    }
}

/// Reuse the direct light buffer over all elevations of an azimuth.
pub struct Exposure {
    pub direct: Vec<f32>,
}
impl Exposure {
    pub fn new(n: usize) -> Self {
        Self {
            direct: vec![0.; n],
        }
    }
    /// Samples are (horizontal normal, vertical normal, horizon, dark).
    /// Return the Matthews correlation coefficient before centering.
    pub fn illuminate(
        &mut self,
        elevation: f64,
        samples: impl Iterator<Item = (f32, f32, f32, bool)>,
    ) -> f64 {
        let el = elevation.to_radians();
        let (cos, sin, tan) = (
            libm::cos(el) as f32,
            libm::sin(el) as f32,
            libm::tan(el) as f32,
        );
        let (mut ns, mut tp, mut nd) = (0, 0, 0);
        for (slot, (xy, up, h, dark)) in self.direct.iter_mut().zip(samples) {
            nd += usize::from(dark);
            let lit = h < tan;
            let value = (xy * cos + up * sin).max(0.) * u8::from(lit) as f32;
            *slot = value;
            if !lit || value < 0.15 {
                ns += 1;
                tp += usize::from(dark);
            }
        }
        let (fp, miss) = (ns - tp, nd - tp);
        let tn = self.direct.len() - tp - fp - miss;
        let denom =
            ((tp + fp) as f64 * (tp + miss) as f64 * (tn + fp) as f64 * (tn + miss) as f64).sqrt();
        let numer = tp as i64 * tn as i64 - fp as i64 * miss as i64;
        if denom > 0. {
            numer as f64 / denom
        } else {
            0.
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn refined_angles_wrap() {
        let (az, el) = angles(Some((0., 25.)));
        assert_eq!(az[0], 350.);
        assert_eq!(&el, [25., 26., 27., 28., 29., 30.].as_slice());
        assert_eq!(angles(None).1.last(), Some(&80.));
        assert_eq!(angles(Some((355., 80.))).0[10], 5.);
    }
    #[test]
    fn first_maximum() {
        assert_eq!(winner([(0., 1.), (0.5, 0.)].into_iter()), Some(0));
        assert_eq!(
            winner([(1., 0.), (f64::NAN, 1.), (f64::NAN, 2.)].into_iter()),
            Some(1)
        );
    }
    #[test]
    fn stop_at_pad() {
        let mut m = Horizon::new((12, 12), 1., 5, 2, 90., 80., 1., 2).unwrap();
        let mut calls = 0;
        while m.pending() {
            m.advance(&[3.; 144], (12, 12)).unwrap();
            calls += 1;
        }
        assert_eq!(calls, 2);
        assert_eq!(m.finish().1, [0.; 4]);
    }
    #[test]
    fn reject_changed_grid() {
        let mut m = Horizon::new((10, 10), 1., 4, 2, 90., 80., 1., 2).unwrap();
        assert!(m.advance(&[0.; 100], (20, 5)).is_err());
    }
    #[test]
    fn direct_and_cast_shadow() {
        let mut s = Exposure::new(2);
        let m = s.illuminate(30., [(1., 0., 1., true), (0., 1., 0., false)].into_iter());
        assert_eq!(m, 1.);
        assert_eq!(s.direct, [0., 0.5]);
    }
    #[test]
    fn horizontal_sun_has_no_limit() {
        assert_eq!(march_limit(0., 1., 0.), None);
    }
}
