//! Shared numeric spelling for wire frames and launcher cache files.
use std::fmt::Write as _;

/// A float as Python's repr writes it (float_repr_style "short": PyOS_double_to_string(x, 'r', 0, ADD_DOT_0)).
pub fn push_f64(out: &mut Vec<u8>, x: f64) {
    if x.is_nan() {
        out.extend_from_slice(b"NaN");
        return;
    }
    if x.is_infinite() {
        out.extend_from_slice(if x > 0.0 { b"Infinity" } else { b"-Infinity" });
        return;
    }
    if x == 0.0 {
        out.extend_from_slice(if x.is_sign_negative() {
            b"-0.0"
        } else {
            b"0.0"
        });
        return;
    }
    // Rust's LowerExp without a precision is the shortest round-trip digits (as Python's repr: David Gay's mode 0)
    let mut s = String::with_capacity(32);
    let _ = write!(s, "{:e}", x.abs());
    // ... but its last digit is not always the closest one (Grisu): Python's is the correctly rounded value at that
    // length whenever that reads back the same (at a power of two's lopsided interval it may not: the shortest then)
    let n = s.find('e').unwrap_or(s.len()) - usize::from(s.contains('.'));
    let mut t = String::with_capacity(32);
    let _ = write!(t, "{:.*e}", n.saturating_sub(1), x.abs());
    if t.parse::<f64>() == Ok(x.abs()) {
        s = t;
    }
    let (mant, exp) = s.split_once('e').unwrap_or((&s, "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    let digits: Vec<u8> = mant.bytes().filter(|&b| b != b'.').collect();
    let n = digits.len() as i32;
    let decpt = exp + 1; // the decimal point's place after the first digit
    if x < 0.0 {
        out.push(b'-');
    }
    if decpt <= -4 || decpt > 16 {
        out.push(digits[0]);
        if n > 1 {
            out.push(b'.');
            out.extend_from_slice(&digits[1..]);
        }
        out.push(b'e');
        out.push(if exp < 0 { b'-' } else { b'+' });
        let e = exp.unsigned_abs();
        if e < 10 {
            out.push(b'0');
        }
        out.extend_from_slice(e.to_string().as_bytes());
    } else if decpt <= 0 {
        out.extend_from_slice(b"0.");
        out.extend(std::iter::repeat_n(b'0', (-decpt) as usize));
        out.extend_from_slice(&digits);
    } else if decpt >= n {
        out.extend_from_slice(&digits);
        out.extend(std::iter::repeat_n(b'0', (decpt - n) as usize));
        out.extend_from_slice(b".0");
    } else {
        out.extend_from_slice(&digits[..decpt as usize]);
        out.push(b'.');
        out.extend_from_slice(&digits[decpt as usize..]);
    }
}
