/// Python's math.hypot(x, y), exactly (CPython's vector_norm: the squares summed losslessly after scaling by a power of
/// two, one differential correction): libm's hypot differs from it in the last bit for ~13 % of inputs, enough to change
/// a building's oriented box (2026-10-26). For ports of Python code that calls math.hypot.
pub fn py_hypot(x: f64, y: f64) -> f64 {
    let (ax, ay) = (x.abs(), y.abs());
    if ax.is_infinite() || ay.is_infinite() {
        return f64::INFINITY;
    }
    if ax.is_nan() || ay.is_nan() {
        return f64::NAN;
    }
    let max = ax.max(ay);
    if max == 0.0 {
        return max;
    }
    let max_e = frexp_exp(max);
    if max_e < -1023 {
        return f64::MIN_POSITIVE * py_hypot(ax / f64::MIN_POSITIVE, ay / f64::MIN_POSITIVE);
    }
    let scale = ldexp1(-max_e);
    let dl_mul = |a: f64, b: f64| {
        let z = a * b;
        (z, libm::fma(a, b, -z))
    };
    let dl_fast_sum = |a: f64, b: f64| {
        let s = a + b;
        let z = s - a;
        (s, b - z)
    };
    let (mut csum, mut frac1, mut frac2) = (1.0f64, 0.0f64, 0.0f64);
    for v in [ax, ay] {
        let x = v * scale;
        let (hi, lo) = dl_mul(x, x);
        let (s, e) = dl_fast_sum(csum, hi);
        csum = s;
        frac1 += lo;
        frac2 += e;
    }
    let mut h = (csum - 1.0 + (frac1 + frac2)).sqrt();
    let (hi, lo) = dl_mul(-h, h);
    let (s, e) = dl_fast_sum(csum, hi);
    csum = s;
    frac1 += lo;
    frac2 += e;
    let x = csum - 1.0 + (frac1 + frac2);
    h += x / (2.0 * h);
    h / scale
}

/// frexp's exponent: x = m * 2^e with 0.5 <= m < 1 (x finite, > 0).
fn frexp_exp(x: f64) -> i32 {
    let bits = x.to_bits();
    let e = ((bits >> 52) & 0x7ff) as i32;
    if e == 0 {
        // subnormal: normalise first
        let y = x * f64::from_bits(0x4350000000000000); // 2^54
        return frexp_exp(y) - 54;
    }
    e - 1022
}

/// ldexp(1.0, e) for the exponents vector_norm uses (-1022 ..= 1024).
fn ldexp1(e: i32) -> f64 {
    if (-1022..=1023).contains(&e) {
        f64::from_bits(((e + 1023) as u64) << 52)
    } else if e > 1023 {
        f64::INFINITY
    } else if e >= -1074 {
        f64::from_bits(1u64 << (e + 1074)) // (subnormal: 2^-1024 for a max near f64::MAX)
    } else {
        0.0
    }
}
