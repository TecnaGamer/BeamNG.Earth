//! The seed hash `h01` and what it needs to be bit-identical to the Python engine it was ported from: `repr` of a float, `round(x, 12)`, the key tuple's
//! repr, and Python 3.12's compensated `sum`.
use blake2::digest::{Update, VariableOutput};
use blake2::Blake2bVar;

/// One element of the key tuple of `h01(seed, *keys)`: a str or an int.
#[derive(Clone, Copy, Debug)]
pub enum Key<'a> {
    S(&'a str),
    I(i64),
}

impl<'a> From<&'a str> for Key<'a> {
    fn from(s: &'a str) -> Self {
        Key::S(s)
    }
}
impl From<i64> for Key<'static> {
    fn from(i: i64) -> Self {
        Key::I(i)
    }
}
impl From<usize> for Key<'static> {
    fn from(i: usize) -> Self {
        Key::I(i as i64)
    }
}

/// Python's `repr(float)` for finite values: shortest round-trip digits, exponent form below 1e-4 or from 1e16.
pub fn py_repr_f64(x: f64) -> String {
    if x == 0.0 {
        return if x.is_sign_negative() { "-0.0".into() } else { "0.0".into() };
    }
    let e = format!("{:e}", x.abs()); // shortest digits: "7.704673320444917e-1"
    let (mant, exp) = e.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let decpt = exp + 1; // digits[0..] * 10^(decpt - len)
    let n = digits.len() as i32;
    let sign = if x < 0.0 { "-" } else { "" };
    let body = if -4 < decpt && decpt <= 16 {
        if decpt <= 0 {
            format!("0.{}{}", "0".repeat((-decpt) as usize), digits)
        } else if decpt >= n {
            format!("{}{}.0", digits, "0".repeat((decpt - n) as usize))
        } else {
            format!("{}.{}", &digits[..decpt as usize], &digits[decpt as usize..])
        }
    } else {
        let m = if n == 1 { digits.clone() } else { format!("{}.{}", &digits[..1], &digits[1..]) };
        let x10 = decpt - 1;
        format!("{}e{}{:02}", m, if x10 < 0 { '-' } else { '+' }, x10.abs())
    };
    format!("{sign}{body}")
}

/// Python's `round(x, 12)`: the double nearest the correctly rounded 12-decimal string.
pub fn round12(x: f64) -> f64 {
    format!("{:.12}", x).parse().unwrap()
}

/// 0 <= h < 1: BLAKE2b-64 of the repr of (round(seed, 12), keys), over 2^64.
pub fn h01(seed: f64, keys: &[Key]) -> f64 {
    let parts: Vec<String> = keys
        .iter()
        .map(|k| match k {
            Key::S(s) => format!("'{}'", s), // shortcut: keys are plain ASCII words, no quote or backslash to escape
            Key::I(i) => i.to_string(),
        })
        .collect();
    let tuple = match parts.len() {
        0 => "()".to_string(),
        1 => format!("({},)", parts[0]),
        _ => format!("({})", parts.join(", ")),
    };
    let text = format!("({}, {})", py_repr_f64(round12(seed)), tuple);
    let mut h = Blake2bVar::new(8).unwrap();
    h.update(text.as_bytes());
    let mut out = [0u8; 8];
    h.finalize_variable(&mut out).unwrap();
    u64::from_le_bytes(out) as f64 / 18446744073709551616.0
}

/// Python 3.12's `sum()` of floats (Neumaier compensated).
pub fn py_sum(it: impl IntoIterator<Item = f64>) -> f64 {
    let (mut s, mut c) = (0.0f64, 0.0f64);
    for x in it {
        let t = s + x;
        if s.abs() >= x.abs() {
            c += (s - t) + x;
        } else {
            c += (x - t) + s;
        }
        s = t;
    }
    if c != 0.0 && c.is_finite() {
        s += c;
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repr() {
        assert_eq!(py_repr_f64(0.5), "0.5");
        assert_eq!(py_repr_f64(0.0), "0.0");
        assert_eq!(py_repr_f64(1e-5), "1e-05");
        assert_eq!(py_repr_f64(0.0001), "0.0001");
        assert_eq!(py_repr_f64(1.5e-7), "1.5e-07");
        assert_eq!(py_repr_f64(1e16), "1e+16");
        assert_eq!(py_repr_f64(123456789012345.0), "123456789012345.0");
        assert_eq!(py_repr_f64(0.7704673320444917), "0.7704673320444917");
    }
}
