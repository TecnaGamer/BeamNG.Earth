//! Construct the WGS84 disturbance and recursion tables in degree order.
//! Keep only neighboring coefficient pairs and one derivative factor live.
//! The resulting tables are shared by the mapped cache and the row sums.
const A: f64 = 6378137.;
const F: f64 = 1. / 298.257223563;
const B: f64 = A * (1. - F);
const GM: f64 = 3.986004418e14;
const OMEGA: f64 = 7.292115e-5;
pub(super) const E2: f64 = F * (2. - F);
// sqrt(A * A - B * B) / B, rounded as in the WGS84 reference calculation.
pub(super) const EP: f64 = 0.08209443794969568;
pub(super) const M_RATIO: f64 = OMEGA * OMEGA * (A * A) * B / GM;

pub(super) struct Tables<C, R> {
    pub zonal: Vec<f64>,
    pub coef: C,
    pub ra: R,
    pub rb: R,
    pub log_sect: Vec<f64>,
    pub sect_next: Vec<f64>,
    pub check_every: usize,
    pub off: Vec<i64>,
}

pub(super) struct Model<'a> {
    pub degree: usize,
    pub c: &'a [f64],
    pub s: &'a [f64],
    pub normal: &'a [f64],
    pub gm: f64,
    pub radius: f64,
    pub correction: bool,
}

impl Model<'_> {
    /// Exercise the same writer with owned buffers in the standalone test.
    #[cfg(test)]
    pub fn build<T: Copy + Default>(&self, convert: impl Fn(f64) -> T) -> Tables<Vec<T>, Vec<f64>> {
        let len = self.c.len();
        let cols = if self.correction { 10 } else { 8 };
        self.build_into(
            convert,
            vec![T::default(); len * cols],
            vec![0.; len],
            vec![0.; len],
        )
    }

    pub fn build_into<T: Copy, C: AsMut<[T]>, R: AsMut<[f64]>>(
        &self,
        convert: impl Fn(f64) -> T,
        mut coef: C,
        mut ra: R,
        mut rb: R,
    ) -> Tables<C, R> {
        let nmax = self.degree;
        let len = self.c.len();
        let cols = if self.correction { 10 } else { 8 };
        let a_out = ra.as_mut();
        let b_out = rb.as_mut();
        let mut rows = coef.as_mut().chunks_exact_mut(cols);
        let mut log_sect = Vec::with_capacity(nmax + 1);
        let mut sect_next = Vec::with_capacity(nmax + 1);
        let mut off = Vec::with_capacity(nmax + 2);

        let ratio = A / self.radius;
        let zonal: Vec<_> = self
            .normal
            .iter()
            .enumerate()
            .map(|(n, x)| x * (GM / self.gm) * libm::pow(ratio, n as f64))
            .collect();
        let mut first = [1., self.s[0]];
        if let Some(z) = zonal.first() {
            first[0] -= z;
        }
        let mut prev = [0.; 2];
        let mut here = first;
        let mut down = 0.;
        let mut sector = 0.;
        let mut growth = 2.0_f64;
        let mut i = 0;
        for n in 0..=nmax {
            off.push(i as i64);
            let k = n as f64;
            let t = 2. * k;
            if n > 0 {
                sector += 0.5 * libm::log(if n == 1 { 3. } else { (t + 1.) / t });
            }
            log_sect.push(sector);
            let next = (t + 3.).sqrt();
            sect_next.push(next);
            growth = growth.max(next);
            for m in 0..=n {
                let j = m as f64;
                let (a, b) = (k + j, k - j);
                let (r1, r2) = if m + 2 <= n {
                    let denom = a * b;
                    (
                        (((t - 1.) * (t + 1.)) / denom).sqrt(),
                        (((t + 1.) * (a - 1.) * (b - 1.)) / (denom * (t - 3.))).sqrt(),
                    )
                } else {
                    (0., 0.)
                };
                a_out[i] = r1;
                b_out[i] = r2;
                growth = growth.max(r1 + r2);

                // Preserve the sign of zero across degree boundaries. The
                // zero multiplier still sees the adjacent degree's value.
                let mut after = if i + 1 < len {
                    [self.c[i + 1], self.s[i + 1]]
                } else {
                    [0.; 2]
                };
                if m == n && i + 1 < len {
                    if let Some(z) = zonal.get(n + 1) {
                        after[0] -= z;
                    }
                }
                let factor = 0.5 * ((a + 1.) * b).sqrt();
                let up = if m == 0 {
                    factor * std::f64::consts::SQRT_2
                } else {
                    factor
                };
                let [c, s] = here;
                let [uc, us] = after.map(|x| up * x);
                let [wc, ws] = prev.map(|x| down * x);
                let row = rows.next().expect("one coefficient row per input pair");
                row[..8].copy_from_slice(
                    &[c, s, j * c, j * s, uc - wc, us + ws, us - ws, uc + wc].map(&convert),
                );
                // The correction slots were zeroed when the arrays were allocated.
                // At order zero the downward derivative rounds differently.
                down = if m == 0 {
                    (k * (k + 1.) / 2.).sqrt()
                } else {
                    factor
                };
                prev = here;
                here = after;
                i += 1;
            }
        }
        off.push(i as i64);
        Tables {
            zonal,
            coef,
            ra,
            rb,
            log_sect,
            sect_next,
            check_every: ((100. / libm::log10(growth)) as usize).max(1),
            off,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn derivatives_keep_signed_zero_only_at_real_neighbors() {
        let mut c = [0.; 10];
        c[6] = -1.;
        let model = Model {
            degree: 3,
            c: &c,
            s: &[0.; 10],
            normal: &[1., 0., 0., 0., 1.],
            gm: GM,
            radius: A,
            correction: true,
        };
        let t = model.build(|x| x as f32);
        assert_eq!(t.off, [0, 1, 3, 6, 10]);
        // End of degree 2 sees negative C_30. End of degree 3 has no
        // following coefficient, even when C_40 exists in the normal series.
        assert_eq!(t.coef[5 * 10 + 4].to_bits(), (-0.0_f32).to_bits());
        assert_eq!(t.coef[9 * 10 + 7].to_bits(), 0);
    }
}
