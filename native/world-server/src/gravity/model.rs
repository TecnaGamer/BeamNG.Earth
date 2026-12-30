//! Scalar WGS84 normal gravity and EGM2008 synthesis, following
//! server/gravity.py and the forward column recursion in earthfast/gravity.rs.
//! The cache provides one degree at a time, so a query holds O(n) values
//! even at degree 2190. Run on a worker outside the connection thread.
use super::{A, B, E2, GM, OMEGA};
use crate::geodesy::Frame;
use libm::{atan2, cos, exp, log, pow, sin};
use std::io;

pub const EGM2008_NMAX: usize = 2190;
pub const EGM2008_A: f64 = 6378136.3;
pub const EGM2008_GM: f64 = 3.986004415e14;
pub const EGM2008_HEIGHT_OFFSET: f64 = -0.41;
const NZONAL: usize = 20;
const OMEGA2: f64 = OMEGA * OMEGA;

/// Scratch reused across all degrees. The reader fills exactly n+1 entries,
/// expanding float32 to double before multiplication. Without a correction
/// triangle the final two columns must be zero.
#[derive(Default)]
pub struct Row {
    pub ra: Vec<f64>,
    pub rb: Vec<f64>,
    pub coef: Vec<[f64; 10]>,
}

pub trait Tables {
    fn nmax(&self) -> usize;
    fn check_every(&self) -> usize;
    fn zonal(&self) -> &[f64];
    fn log_sect(&self) -> &[f64];
    fn sect_next(&self) -> &[f64];
    fn row(&mut self, n: usize, scratch: &mut Row) -> io::Result<()>;
    fn gm(&self) -> f64 {
        EGM2008_GM
    }
    fn radius(&self) -> f64 {
        EGM2008_A
    }
    fn height_offset(&self) -> f64 {
        EGM2008_HEIGHT_OFFSET
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct GravityField {
    /// Magnitude and geodetic components, m/s².
    pub g: f64,
    pub east: f64,
    pub north: f64,
    pub up: f64,
    pub normal: f64,
    pub disturbance: f64,
    pub anomaly: f64,
    /// North-south and east-west deflections, arcseconds.
    pub xi: f64,
    pub eta: f64,
    /// Geoid and ellipsoidal heights, metres.
    pub geoid: f64,
    pub h: f64,
}

// Compensated norm as in earth_ground_query::py_hypot. Recover both
// rounding residuals before correcting the square root. libm::hypot can
// differ by one bit, enough to perturb very high degree harmonics.
fn hypot(x: f64, y: f64) -> f64 {
    let max = x.abs().max(y.abs());
    if !x.is_finite() || !y.is_finite() || max == 0. {
        return libm::hypot(x, y);
    }
    let (_, e) = libm::frexp(max);
    let mut sum = 1.;
    let mut squares = 0.;
    let mut additions = 0.;
    let mut update = |x: f64, y: f64| {
        let z = x * y;
        let next = sum + z;
        squares += libm::fma(x, y, -z);
        additions += z - (next - sum);
        sum = next;
        sum - 1. + (squares + additions)
    };
    let (a, b) = (libm::scalbn(x, -e), libm::scalbn(y, -e));
    update(a, a);
    let h = update(b, b).sqrt();
    libm::scalbn(h + update(-h, h) / (2. * h), e)
}

// TR8350.2 §4.2. Avoid cancellation in q and q' at small eccentricities.
fn q_series(x: f64) -> f64 {
    let x2 = x * x;
    let (mut term, mut s) = (x, 0.);
    for k in 1..40 {
        term *= x2;
        let sign = if k % 2 == 0 { -1. } else { 1. };
        s += sign * (2 * k) as f64 * term / ((2 * k + 1) * (2 * k + 3)) as f64;
    }
    s
}

fn qp_series(x: f64) -> f64 {
    let x2 = x * x;
    let mut s = 0.;
    for k in 1..40 {
        let sign = if k % 2 == 0 { -1. } else { 1. };
        let term = if k == 2 { x2 * x2 } else { pow(x2, k as f64) };
        s += sign * 6. * term / ((2 * k + 1) * (2 * k + 3)) as f64;
    }
    s
}

struct Normal {
    gu: f64,
    gb: f64,
    u: f64,
    root: f64,
    sb: f64,
    cb: f64,
}

fn normal(lat: f64, h: f64) -> Normal {
    let [x, y, z] = Frame::new(lat, 0., h).origin;
    let linear = (A * A - B * B).sqrt();
    let q0 = q_series(linear / B);
    let (p2, z2, e2) = (x * x + y * y, z * z, linear * linear);
    let rr = p2 + z2 - e2;
    let u = (0.5 * rr * (1. + (1. + 4. * e2 * z2 / (rr * rr)).sqrt())).sqrt();
    let ue = u * u + e2;
    let root = ue.sqrt();
    let beta = atan2(z * root, u * p2.sqrt());
    let (sb, cb) = (sin(beta), cos(beta));
    let w = ((u * u + e2 * sb * sb) / ue).sqrt();
    let q = q_series(linear / u);
    let qp = qp_series(linear / u);
    let gu = -(GM / ue + OMEGA2 * (A * A) * linear / ue * (qp / q0) * (0.5 * sb * sb - 1. / 6.)
        - OMEGA2 * u * cb * cb)
        / w;
    let gb = (-OMEGA2 * (A * A) / root * (q / q0) + OMEGA2 * root) * sb * cb / w;
    Normal {
        gu,
        gb,
        u,
        root,
        sb,
        cb,
    }
}

/// Gravity magnitude in m/s² at geodetic latitude in degrees and
/// ellipsoidal height in metres.
pub fn normal_gravity_exact(lat: f64, h: f64) -> f64 {
    let g = normal(lat, h);
    hypot(g.gu, g.gb)
}

/// North and up components in the geodetic frame.
pub fn normal_vector(lat: f64, h: f64) -> (f64, f64) {
    let Normal {
        gu,
        gb,
        u,
        root,
        sb,
        cb,
    } = normal(lat, h);
    let unit = |a: f64, b: f64| {
        let length = (a * a + b * b).sqrt();
        (a / length, b / length)
    };
    let (a, b) = unit(u / root * cb, sb);
    let (c, d) = unit(-root * sb, u * cb);
    let (x, y) = (gu * a - gb * c, gu * b - gb * d);
    let (sp, cp) = (sin(lat.to_radians()), cos(lat.to_radians()));
    (-sp * x + cp * y, cp * x + sp * y)
}

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "invalid gravity tables or query",
    )
}

#[derive(Default)]
struct Degree {
    potential: f64,
    longitude: f64,
    latitude: f64,
    correction: f64,
    zonal: f64,
    derivative: f64,
    radial: f64,
}

fn weight(z: f64) -> f64 {
    if z > -650. {
        exp(z)
    } else {
        0.
    }
}

// Keep cosine and sine sums separate and in increasing order. Reducing
// these 20 values first saves retaining two ten-column matrices per degree.
fn combine(p: &[f64], wc: &[f64], ws: &[f64], row: &Row, cl: f64, sl: f64) -> Degree {
    let mut c = [0.; 10];
    let mut s = [0.; 10];
    for (m, v) in row.coef.iter().enumerate() {
        let (yc, ys) = (p[m] * wc[m], p[m] * ws[m]);
        if yc == 0. && ys == 0. {
            continue;
        }
        for j in 0..10 {
            c[j] += yc * v[j];
            s[j] += ys * v[j];
        }
    }
    Degree {
        potential: c[0] + s[1],
        longitude: c[3] - s[2],
        latitude: -(cl * (c[4] + s[6]) + sl * (c[5] - s[7])),
        correction: c[8] + s[9],
        ..Default::default()
    }
}

fn row_sums(model: &mut impl Tables, t: f64, u: f64, lam: f64) -> io::Result<Vec<Degree>> {
    let last = model.nmax();
    let every = model.check_every();
    if last > EGM2008_NMAX
        || every == 0
        || model.zonal().len() <= NZONAL.min(last)
        || model.log_sect().len() <= last
        || model.sect_next().len() <= last
    {
        return Err(invalid());
    }
    let size = last + 1;
    let lu = log(u);
    let mut log_s: Vec<_> = (0..size)
        .map(|m| model.log_sect()[m] + m as f64 * lu)
        .collect();
    let mut w: Vec<_> = log_s.iter().copied().map(weight).collect();
    let mut wc: Vec<_> = (0..size).map(|m| w[m] * cos(m as f64 * lam)).collect();
    let mut ws: Vec<_> = (0..size).map(|m| w[m] * sin(m as f64 * lam)).collect();
    let (cl, sl) = (cos(lam), sin(lam));
    let (mut p2, mut p1, mut pn) = (vec![0.; size], vec![0.; size], vec![0.; size]);
    let mut row = Row {
        ra: Vec::with_capacity(size),
        rb: Vec::with_capacity(size),
        coef: Vec::with_capacity(size),
    };
    let mut out = Vec::with_capacity(size);
    for n in 0..size {
        let k = n + 1;
        row.ra.resize(k, 0.);
        row.rb.resize(k, 0.);
        row.coef.resize(k, [0.; 10]);
        model.row(n, &mut row)?;
        if row.ra.len() != k || row.rb.len() != k || row.coef.len() != k {
            return Err(invalid());
        }
        for m in 0..n.saturating_sub(1) {
            pn[m] = row.ra[m] * p1[m] * t - row.rb[m] * p2[m];
        }
        if n > 0 {
            pn[n - 1] = model.sect_next()[n - 1] * t * p1[n - 1];
        }
        pn[n] = 1.;
        if n > 0 && n % every == 0 {
            for m in 0..n {
                let mag = pn[m].abs().max(p1[m].abs());
                if mag > 1e100 {
                    pn[m] /= mag;
                    p1[m] /= mag;
                    log_s[m] += log(mag);
                    w[m] = weight(log_s[m]);
                    wc[m] = w[m] * cos(m as f64 * lam);
                    ws[m] = w[m] * sin(m as f64 * lam);
                }
            }
        }
        let mut sum = combine(&pn, &wc, &ws, &row, cl, sl);
        if n <= NZONAL {
            let z = model.zonal()[n];
            sum.zonal = pn[0] * w[0] * z;
            if n > 0 {
                sum.derivative = ((n * (n + 1)) as f64 / 2.).sqrt() * (pn[1] * w[1]) * z;
            }
        }
        out.push(sum);
        std::mem::swap(&mut p2, &mut p1);
        std::mem::swap(&mut p1, &mut pn);
    }
    Ok(out)
}

/// WGS84 normal zonal terms up to degree 20, before conversion to the
/// geopotential model's mass and radius (Heiskanen and Moritz, eq. 2-92).
pub fn normal_zonal_coefficients() -> [f64; NZONAL + 1] {
    let ep = (A * A - B * B).sqrt() / B;
    let j2 = E2 / 3. * (1. - 2. * super::M_RATIO * ep / (15. * q_series(ep)));
    let mut c = [0.; NZONAL + 1];
    c[0] = 1.;
    for n in 1..=NZONAL / 2 {
        let sign = if n % 2 == 0 { -1. } else { 1. };
        let power = if n == 2 { E2 * E2 } else { pow(E2, n as f64) };
        let j = sign * 3. * power / ((2 * n + 1) * (2 * n + 3)) as f64
            * (1. - n as f64 + (5 * n) as f64 * j2 / E2);
        c[2 * n] = -j / ((4 * n + 1) as f64).sqrt();
    }
    c
}

// dnp.matmul's one-dimensional inner product and np.sum both use
// NumPy's pairwise reduction for long rows, with eight lanes up to 128.
fn pairwise(values: &[f64]) -> f64 {
    if values.len() > 128 {
        let (a, b) = values.split_at((values.len() / 2) & !7);
        return pairwise(a) + pairwise(b);
    }
    let (lanes, tail) = values.as_chunks::<8>();
    let Some((&first, rest)) = lanes.split_first() else {
        return tail.iter().fold(-0., |s, x| s + x);
    };
    let mut v = first;
    for a in rest {
        for i in 0..8 {
            v[i] += a[i];
        }
    }
    let head = ((v[0] + v[1]) + (v[2] + v[3])) + ((v[4] + v[5]) + (v[6] + v[7]));
    tail.iter().fold(head, |s, x| s + x)
}

fn direction(x: f64, y: f64, z: f64) -> (f64, f64, f64) {
    let p = hypot(x, y);
    let r = hypot(p, z);
    (r, z / r, p / r)
}

/// Synthesis uses the original direction for all degrees. Mean sea
/// level input changes the radius after evaluating the geoid.
pub fn field(
    model: &mut impl Tables,
    lat: f64,
    lon: f64,
    h: f64,
    msl: bool,
) -> io::Result<GravityField> {
    if !lat.is_finite() || !lon.is_finite() || !h.is_finite() {
        return Err(invalid());
    }
    let lat = lat.clamp(-90. + 1e-9, 90. - 1e-9);
    let [x, y, z] = Frame::new(lat, lon, h).origin;
    let (mut r, mut t, mut u) = direction(x, y, z);
    let mut rows = row_sums(model, t, u, atan2(y, x))?;
    let (a, gm) = (model.radius(), model.gm());
    let re = A * B / hypot(B * u, A * t);
    let mut scratch = vec![0.; rows.len()];
    let mut reduce = |s: &[Degree], term: fn(usize, &Degree) -> f64, matmul: bool| {
        let values = &mut scratch[..s.len()];
        for (i, y) in s.iter().enumerate() {
            values[i] = term(i, y);
        }
        if matmul && values.len() <= 8 {
            values[1..].iter().fold(values[0], |v, x| v + x)
        } else {
            0. + pairwise(values)
        }
    };
    let potential = |_: usize, v: &Degree| v.radial * v.potential;
    for (n, v) in rows.iter_mut().enumerate() {
        v.radial = pow(a / re, n as f64);
    }
    let t0 = gm / re * reduce(&rows, potential, true) - (gm - GM) / re;
    let lat_e = atan2(t, u * (1. - E2)).to_degrees();
    let corr = reduce(&rows, |_, v| v.correction, false);
    let geoid = t0 / normal_gravity_exact(lat_e, 0.) + corr + model.height_offset();
    let mut h = h;
    if msl {
        h += geoid;
        let [x, y, z] = Frame::new(lat, lon, h).origin;
        (r, t, u) = direction(x, y, z);
    }
    for (n, v) in rows.iter_mut().enumerate() {
        v.radial = pow(a / r, n as f64);
    }
    let gr = gm / r;
    let total = gr * reduce(&rows, potential, true);
    let dr = -gr / r
        * reduce(
            &rows,
            |n, v| v.radial * ((n + 1) as f64 * v.potential),
            true,
        );
    let dphi = gr * reduce(&rows, |_, v| v.radial * v.latitude, true);
    let dlam = gr * reduce(&rows, |_, v| v.radial * v.longitude, true);
    let zon = &rows[..rows.len().min(NZONAL + 1)];
    let ur = -gr / r * reduce(zon, |n, v| v.radial * ((n + 1) as f64 * v.zonal), true);
    let uphi = gr * reduce(zon, |_, v| v.radial * v.derivative, true);
    let d = lat.to_radians() - atan2(t, u);
    let (cd, sd) = (cos(d), sin(d));
    let north_c = uphi / r - OMEGA2 * r * u * t + dphi / r;
    let radial = ur + OMEGA2 * r * u * u + dr;
    let east = dlam / (r * u);
    let north = cd * north_c - sd * radial;
    let up = sd * north_c + cd * radial;
    let g = (east * east + north * north + up * up).sqrt();
    let normal = normal_gravity_exact(lat, h);
    let rad2as = 180. / std::f64::consts::PI * 3600.;
    if ![g, normal, total, geoid, dr]
        .into_iter()
        .all(f64::is_finite)
        || normal <= 0.
    {
        return Err(invalid());
    }
    Ok(GravityField {
        g,
        east,
        north,
        up,
        normal,
        disturbance: g - normal,
        anomaly: -dr - 2. * total / r,
        xi: -(cd * (dphi / r) - sd * dr) / normal * rad2as,
        eta: -east / normal * rad2as,
        geoid,
        h,
    })
}

pub fn geoid_height(model: &mut impl Tables, lat: f64, lon: f64) -> io::Result<f64> {
    Ok(field(model, lat, lon, 0., false)?.geoid)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Exercise the degree loop without shipping a large coefficient fixture.
    // Generated from dev 8c09ea1, earthfast 703: GravityModel with zero
    // length-512-degree triangles, replacing all ten derived columns with
    // the explicit float32 pattern below. These test derivatives are synthetic.
    struct Synthetic {
        n: usize,
        log: Vec<f64>,
        next: Vec<f64>,
        zonal: [f64; NZONAL + 1],
    }

    impl Synthetic {
        fn new() -> Self {
            let n = 512;
            let mut zonal = normal_zonal_coefficients();
            for (i, v) in zonal.iter_mut().enumerate() {
                *v = *v * (GM / EGM2008_GM) * pow(A / EGM2008_A, i as f64);
            }
            let mut logs = vec![0.; n + 1];
            logs[1] = 0.5 * log(3.);
            for i in 2..=n {
                logs[i] = logs[i - 1] + 0.5 * log((2 * i + 1) as f64 / (2 * i) as f64);
            }
            let next = (0..=n).map(|i| ((2 * i + 3) as f64).sqrt()).collect();
            Self {
                n,
                log: logs,
                next,
                zonal,
            }
        }
    }

    impl Tables for Synthetic {
        fn nmax(&self) -> usize {
            self.n
        }
        fn check_every(&self) -> usize {
            66
        }
        fn log_sect(&self) -> &[f64] {
            &self.log
        }
        fn sect_next(&self) -> &[f64] {
            &self.next
        }
        fn zonal(&self) -> &[f64] {
            &self.zonal
        }
        fn row(&mut self, n: usize, row: &mut Row) -> io::Result<()> {
            for m in 0..n.saturating_sub(1) {
                let den = (n - m) * (n + m);
                row.ra[m] = (((2 * n - 1) * (2 * n + 1)) as f64 / den as f64).sqrt();
                row.rb[m] = (((2 * n + 1) * (n + m - 1) * (n - m - 1)) as f64
                    / (den * (2 * n - 3)) as f64)
                    .sqrt();
            }
            for (m, c) in row.coef.iter_mut().enumerate() {
                let x = ((n * (n + 1) / 2 + m) % 7) as f64 - 3.;
                for (j, v) in c.iter_mut().enumerate() {
                    let scale = if j < 8 { 1e-12 } else { 1e-6 };
                    *v = f64::from((x * (j + 1) as f64 * scale) as f32);
                }
            }
            Ok(())
        }
    }

    #[test]
    fn degree_512_with_msl_and_correction() {
        let mut tables = Synthetic::new();
        assert_eq!(
            field(&mut tables, 43.2965, 5.3698, 20., true).unwrap(),
            GravityField {
                g: 9.804595564131434,
                east: 3.954296133216834e-09,
                north: -1.564581271415455e-07,
                up: -9.804595564131432,
                normal: 9.804596557840672,
                disturbance: -9.93709237562257e-07,
                anomaly: -9.897358151936445e-07,
                xi: -5.9785501991713955e-05,
                eta: -8.318874937381864e-05,
                geoid: -0.40694120840367987,
                h: 19.59305879159632,
            }
        );
        assert_eq!(
            geoid_height(&mut tables, -34., 122.).unwrap(),
            -0.40619700804870096
        );
        assert_eq!(
            field(&mut tables, 90., 180., 8000., false).unwrap().geoid,
            -0.7237241278609003
        );
    }

    #[test]
    fn reject_invalid_inputs_before_the_first_row() {
        let mut tables = Synthetic::new();
        assert!(field(&mut tables, f64::NAN, 0., 0., false).is_err());
        tables.n = usize::MAX;
        assert!(geoid_height(&mut tables, 0., 0.).is_err());
        tables.n = 512;
        tables.log.pop();
        assert!(geoid_height(&mut tables, 0., 0.).is_err());
    }

    #[test]
    fn exact_normal_at_height() {
        assert_eq!(normal_gravity_exact(43.2965, 20.), 9.804595302142163);
        assert_eq!(
            normal_vector(43.2965, 20.),
            (-1.6260811985802093e-07, -9.804595302142163)
        );
    }
}
