//! A converted EGM2008 cache can exist before the Python provider builds
//! its large recurrence tables. Stream the four source triangles directly
//! and construct only the row about to be used. No derived writes.
use super::{
    cache::Npy,
    model::{normal_zonal_coefficients, Row, Tables, EGM2008_A, EGM2008_GM, EGM2008_NMAX},
    A, GM,
};
use std::{io, path::Path};

const fn offset(n: usize) -> usize {
    n * (n + 1) / 2
}
const STRIDE: usize = offset(EGM2008_NMAX + 1);
// The last degrees of the correction triangle in the converted file are padding.
const CORRECTION: usize = 2160;
fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid EGM2008 coefficients")
}

pub struct Raw {
    file: Npy,
    nmax: usize,
    every: usize,
    zonal: [f64; 21],
    log_sect: Vec<f64>,
    sect_next: Vec<f64>,
    columns: [Vec<f64>; 4],
    buffer: Vec<u8>,
    factors: Vec<f64>,
}

impl Raw {
    pub fn open(path: &Path, nmax: usize) -> io::Result<Self> {
        if !(1..=EGM2008_NMAX).contains(&nmax) {
            return Err(invalid());
        }
        let file = Npy::open(path, "<f8", 4, STRIDE)?;
        let mut zonal = normal_zonal_coefficients();
        for (n, c) in zonal.iter_mut().enumerate() {
            let r = A / EGM2008_A;
            *c = *c
                * (GM / EGM2008_GM)
                * if n == 2 {
                    r * r
                } else {
                    libm::pow(r, n as f64)
                };
        }
        let mut log_sect = vec![0.; nmax + 1];
        let mut sect_next = vec![0.; nmax + 1];
        for m in 0..=nmax {
            let k = 2. * m as f64;
            if m > 0 {
                log_sect[m] =
                    log_sect[m - 1] + 0.5 * libm::log(if m == 1 { 3. } else { (k + 1.) / k });
            }
            sect_next[m] = (k + 3.).sqrt();
        }
        // The largest step is sectoral except when stopping at degree
        // 2 or 3, where ra(2,0) + rb(2,0) is the larger bound.
        let growth = if matches!(nmax, 2 | 3) {
            3.75_f64.sqrt() + 1.25_f64.sqrt()
        } else {
            sect_next[nmax]
        };
        let every = (100. / libm::log10(growth)) as usize;
        Ok(Self {
            file,
            nmax,
            every,
            zonal,
            log_sect,
            sect_next,
            columns: std::array::from_fn(|_| vec![0.; nmax + 1]),
            factors: vec![0.; nmax + 1],
            buffer: Vec::with_capacity(8 * (nmax + 1)),
        })
    }
}

impl Tables for Raw {
    fn nmax(&self) -> usize {
        self.nmax
    }
    fn check_every(&self) -> usize {
        self.every
    }
    fn zonal(&self) -> &[f64] {
        &self.zonal
    }
    fn log_sect(&self) -> &[f64] {
        &self.log_sect
    }
    fn sect_next(&self) -> &[f64] {
        &self.sect_next
    }
    fn row(&mut self, n: usize, row: &mut Row) -> io::Result<()> {
        if n > self.nmax
            || row.ra.len() != n + 1
            || row.rb.len() != n + 1
            || row.coef.len() != n + 1
        {
            return Err(invalid());
        }
        for (i, column) in self.columns.iter_mut().enumerate() {
            if i >= 2 && n > CORRECTION {
                column[..=n].fill(0.);
                continue;
            }
            self.file
                .read_f64(i * STRIDE + offset(n), &mut column[..=n], &mut self.buffer)?;
        }
        let [c, s, cc, cs] = &mut self.columns;
        if n == 0 {
            c[0] = 1.;
        }
        if let Some(zonal) = self.zonal.get(n) {
            c[0] -= zonal;
        }
        let k = n as f64;
        let t = 2. * k;
        row.ra[n] = 0.;
        row.rb[n] = 0.;
        if n > 0 {
            row.ra[n - 1] = 0.;
            row.rb[n - 1] = 0.;
        }
        let inner = n.saturating_sub(1);
        let ra = &mut row.ra[..inner];
        let rb = &mut row.rb[..inner];
        for m in 0..inner {
            let j = m as f64;
            let (a, b) = (k + j, k - j);
            ra[m] = (((t - 1.) * (t + 1.)) / (a * b)).sqrt();
            rb[m] = (((t + 1.) * (a - 1.) * (b - 1.)) / (a * b * (t - 3.))).sqrt();
        }
        // For m >= 2 the down factor is the previous order's up factor.
        // Keep the zonal boundary's two distinct rounding paths.
        let factors = &mut self.factors[..=n];
        for (m, x) in factors.iter_mut().enumerate() {
            let j = m as f64;
            *x = 0.5 * ((k + j + 1.) * (k - j)).sqrt();
        }
        let mut bad = false;
        for m in 0..=n {
            let j = m as f64;
            let up = if m == 0 {
                factors[m] * std::f64::consts::SQRT_2
            } else {
                factors[m]
            };
            let down = if m == 1 {
                (k * (k + 1.) / 2.).sqrt()
            } else if m > 1 {
                factors[m - 1]
            } else {
                0.
            };
            let shift = |v: &[f64]| {
                let u = if m < n { up * v[m + 1] } else { 0. };
                let w = if m > 0 { down * v[m - 1] } else { 0. };
                (u - w, u + w)
            };
            let (p1, p4) = shift(c);
            let (p3, p2) = shift(s);
            // Match the default derived float32 coefficients, retaining
            // double precision for the recursion and vector sums.
            let coef =
                [c[m], s[m], j * c[m], j * s[m], p1, p2, p3, p4, cc[m], cs[m]].map(|v| v as f32);
            for v in coef {
                bad |= !v.is_finite();
            }
            row.coef[m] = coef.map(f64::from);
        }
        if bad {
            return Err(invalid());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::gravity::model::field;
    use std::{
        fs,
        io::{Seek, SeekFrom, Write},
    };

    #[test]
    fn converted_rows_match_dev_at_multiple_truncations() {
        let path =
            std::env::temp_dir().join(format!("earth-gravity-raw-{}.npy", std::process::id()));
        let mut file = fs::File::create_new(&path).unwrap();
        let header =
            format!("{{'descr': '<f8', 'fortran_order': False, 'shape': (4, {STRIDE}), }}");
        file.write_all(b"\x93NUMPY\x01\x00\x76\x00").unwrap();
        writeln!(file, "{header:<117}").unwrap();
        file.set_len((128 + 4 * STRIDE * 8) as u64).unwrap();
        for col in 0..4 {
            file.seek(SeekFrom::Start((128 + col * STRIDE * 8) as u64))
                .unwrap();
            for i in 0..offset(37) {
                file.write_all(&(i as f64 * 1e-11 * (col + 1) as f64).to_le_bytes())
                    .unwrap();
            }
        }
        drop(file);
        // gravity.GravityModel with c,s,corr_c,corr_s = arange(L)*1e-11*(column+1).
        for (n, every, g) in [
            (1, 286, 9.809419906280208),
            (2, 206, 9.804176006296446),
            (3, 206, 9.804176019105938),
            (36, 106, 9.804161737891935),
        ] {
            let mut raw = Raw::open(&path, n).unwrap();
            assert_eq!(raw.check_every(), every);
            for _ in 0..2 {
                assert_eq!(field(&mut raw, 45., 30., 1500., true).unwrap().g, g);
            }
        }
        assert!(Raw::open(&path, 2191).is_err());
        let mut bad = fs::OpenOptions::new().write(true).open(&path).unwrap();
        bad.seek(SeekFrom::Start(136)).unwrap();
        bad.write_all(&f64::NAN.to_le_bytes()).unwrap();
        drop(bad);
        let mut raw = Raw::open(&path, 36).unwrap();
        assert!(field(&mut raw, 0., 0., 0., true).is_err());
        drop(raw);
        fs::remove_file(path).unwrap();
    }
}
