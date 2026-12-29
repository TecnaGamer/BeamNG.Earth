//! WGS84 normal gravity, TR8350.2 equations 4-1 to 4-12. The exact
//! calculation takes coordinates from the existing geodesy kernel.
use super::wgs84::{A, B, E2, F, GM, M_RATIO, OMEGA};
use libm::{atan2, cos, pow, sin};
const OMEGA2: f64 = OMEGA * OMEGA;
pub(super) const GAMMA_E: f64 = 9.7803253359;
const GAMMA_P: f64 = 9.8321849378;
pub(super) const K: f64 = B * GAMMA_P / (A * GAMMA_E) - 1.;

/// NumPy retains latitude precision until the first height operation.
/// r applies the rounding of one ufunc result or weak scalar operand.
fn surface(phi: f64, r: impl Fn(f64) -> f64) -> (f64, f64) {
    let s = r(sin(phi));
    let s2 = r(s * s);
    let num = r(r(GAMMA_E) * r(1. + r(r(K) * s2)));
    let den = r(r(1. - r(r(E2) * s2)).sqrt());
    let correction = r(r(1. + F + M_RATIO) - r(r(2. * F) * s2));
    (r(num / den), correction)
}

pub fn approximate(phi: f64, height: f64, r: impl Fn(f64) -> f64 + Copy) -> f64 {
    let (g0, correction) = surface(phi, r);
    let slope = r(r(2. / A) * correction);
    g0 * (1. - slope * height + 3. * height * height / (A * A))
}

pub fn gradient(phi: f64, radius: f64, r: impl Fn(f64) -> f64 + Copy) -> f64 {
    let (g0, correction) = surface(phi, r);
    r(r(r(-2. * g0) / radius) * correction)
}

// TR8350.2 §4.2. Avoid cancellation in q and q' at small eccentricities.
pub fn q_series(x: f64) -> f64 {
    let x2 = x * x;
    let (mut term, mut s) = (x, 0.);
    for k in 1..40 {
        term *= x2;
        let sign = if k % 2 == 0 { -1. } else { 1. };
        s += sign * (2 * k) as f64 * term / ((2 * k + 1) * (2 * k + 3)) as f64;
    }
    s
}

pub fn qp_series(x: f64) -> f64 {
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

#[derive(Debug, PartialEq)]
pub enum Domain {
    NegativeRoot,
    ZeroDivision,
}

fn normal([x, y, z]: [f64; 3], q0: f64) -> Result<Normal, Domain> {
    let linear = (A * A - B * B).sqrt();
    let (p2, z2, e2) = (x * x + y * y, z * z, linear * linear);
    let rr = p2 + z2 - e2;
    if rr * rr == 0. {
        return Err(Domain::ZeroDivision);
    }
    if rr < 0. {
        return Err(Domain::NegativeRoot);
    }
    let u = (0.5 * rr * (1. + (1. + 4. * e2 * z2 / (rr * rr)).sqrt())).sqrt();
    if u == 0. || q0 == 0. {
        return Err(Domain::ZeroDivision);
    }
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
    Ok(Normal {
        gu,
        gb,
        u,
        root,
        sb,
        cb,
    })
}

/// Gravity magnitude in m/s² at the point in ECEF metres.
pub fn magnitude(ecef: [f64; 3], q0: f64) -> Result<f64, Domain> {
    let g = normal(ecef, q0)?;
    Ok(crate::py_hypot(g.gu, g.gb))
}

/// North and up components in the geodetic frame.
pub fn vector(ecef: [f64; 3], phi: f64, q0: f64) -> Result<(f64, f64), Domain> {
    let Normal {
        gu,
        gb,
        u,
        root,
        sb,
        cb,
    } = normal(ecef, q0)?;
    let unit = |a: f64, b: f64| {
        let length = (a * a + b * b).sqrt();
        (a / length, b / length)
    };
    let (a, b) = unit(u / root * cb, sb);
    let (c, d) = unit(-root * sb, u * cb);
    let (x, y) = (gu * a - gb * c, gu * b - gb * d);
    let (sp, cp) = (sin(phi), cos(phi));
    Ok((-sp * x + cp * y, cp * x + sp * y))
}
