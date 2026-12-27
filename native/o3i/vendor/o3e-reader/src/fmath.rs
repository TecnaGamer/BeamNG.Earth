use crate::error::{Code, Result};
pub use libm::{atan2, cos, hypot, sin};
use std::cmp::Ordering;

/// Same IEEE square root as the injected oracle function.
pub fn sqrt(x: f64) -> f64 {
    x.sqrt()
}

pub fn js_round(x: f64) -> f64 {
    let t = x.trunc();
    let d = x - t;
    if d >= 0.5 {
        t + 1.
    } else if d < -0.5 {
        t - 1.
    } else {
        t
    }
}
pub fn js_min(x: f64, y: f64) -> f64 {
    if x.is_nan() || y.is_nan() {
        f64::NAN
    } else if x.total_cmp(&y).is_lt() {
        x
    } else {
        y
    }
}
pub fn js_max(x: f64, y: f64) -> f64 {
    if x.is_nan() || y.is_nan() {
        f64::NAN
    } else if x.total_cmp(&y).is_gt() {
        x
    } else {
        y
    }
}
pub fn compare(x: f64, y: f64) -> Result<Ordering> {
    x.partial_cmp(&y).ok_or(Code::NonFinite.at(0))
}

/// Fixed input sequence for the cross-target smoke test.
pub fn smoke() -> [u8; 32] {
    use sha2::{Digest, Sha256};
    let mut hash = Sha256::new();
    for i in 0..2_000_000 {
        let x = (f64::from(i) - 1_000_000.) / 7919.;
        let y = x * 0.375 + 0.25;
        let mixed = ((x * x + y * y).sqrt() / 3. - y.floor()) * x;
        for v in [sin(x), cos(x), atan2(y, x), hypot(x, y), mixed] {
            hash.update(v.to_le_bytes());
        }
    }
    hash.finalize().into()
}

pub fn js_sign(x: f64) -> f64 {
    if x > 0. {
        1.
    } else if x < 0. {
        -1.
    } else {
        x
    }
}

pub fn py_round(x: f64) -> f64 {
    let f = x.floor();
    let d = x - f;
    if d > 0.5 {
        f + 1.
    } else if d < 0.5 || f % 2. == 0. {
        f
    } else {
        f + 1.
    }
}

/// The exact products differ from 1 by 2^-54, 2^-56 and 2^-58.
/// Rounding the product before subtracting 1 must erase those differences.
pub fn no_fma() -> bool {
    use std::hint::black_box;
    [134217728., 268435456., 536870912.]
        .into_iter()
        .all(|scale| {
            let (a, b, c) = black_box((1. + 1. / scale, 1. - 1. / scale, -1.));
            a * b + c == 0.
        })
}

#[cfg(test)]
mod facade_tests {
    use super::*;
    #[test]
    fn arithmetic() {
        assert!(no_fma());
        assert_eq!(std::f64::consts::PI.to_bits(), 0x400921fb54442d18);
        for x in [-0., 0., -1., 1.] {
            assert_eq!(js_sign(x).to_bits(), x.to_bits());
        }
        assert!(js_sign(f64::NAN).is_nan());
        assert_eq!([-2.5, -1.5, 0.5, 2.5].map(py_round), [-2., -2., 0., 2.]);
    }
}
