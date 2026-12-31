//! Numeric text in COLLADA traffic models. Keep the array reader's decimal
//! grammar and signed overflow behaviour independent of the platform C long.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InvalidNumber;

fn space(c: char) -> bool {
    matches!(c, ' ' | '\t'..='\r')
}

// Estimate on a short prefix. Never reserve the worst case for a large,
// malformed field containing one number.
fn capacity(text: &str) -> usize {
    let n = text.len();
    if n < 512 {
        return 0;
    }
    let sample = &text.as_bytes()[..512];
    let words = sample
        .windows(2)
        .filter(|pair| space(pair[0] as char) && !space(pair[1] as char))
        .count();
    (n / 512 * (words + 1)).min(1 << 20)
}

fn tokens(text: &str) -> impl Iterator<Item = &str> {
    text.split(space).filter(|s| !s.is_empty())
}

fn decimal(token: &str) -> Result<f64, InvalidNumber> {
    // The legacy reader accepts an optional, ignored NaN payload. Even
    // a negative NaN has the canonical positive quiet NaN bit pattern.
    let unsigned = token.strip_prefix(['+', '-']).unwrap_or(token);
    if unsigned
        .as_bytes()
        .get(..3)
        .is_some_and(|s| s.eq_ignore_ascii_case(b"nan"))
    {
        let tail = &unsigned[3..];
        if tail.is_empty()
            || tail.strip_prefix('(').is_some_and(|payload| {
                payload
                    .strip_suffix(')')
                    .unwrap_or(payload)
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_')
            })
        {
            return Ok(f64::NAN);
        }
        return Err(InvalidNumber);
    }
    token.parse().map_err(|_| InvalidNumber)
}

pub fn floats(text: &str) -> Result<Vec<f64>, InvalidNumber> {
    let mut values = Vec::with_capacity(capacity(text));
    for token in tokens(text) {
        values.push(decimal(token)?);
    }
    // Nonempty, whitespace-only fields produce a single sentinel.
    if values.is_empty() && !text.is_empty() {
        values.push(-1.);
    }
    Ok(values)
}

fn integer(digits: &str, negative: bool) -> Result<i64, InvalidNumber> {
    let mut n = 0u64;
    for b in digits.bytes() {
        let digit = b.wrapping_sub(b'0');
        if digit > 9 {
            return Err(InvalidNumber);
        }
        n = n.saturating_mul(10).saturating_add(u64::from(digit));
    }
    // Overflow of either sign yields the maximum signed value. The i32
    // index array then narrows the low bits of that i64, just as for inputs
    // that fit in i64 but exceed i32.
    if n > i64::MAX as u64 + u64::from(negative) {
        return Ok(i64::MAX);
    }
    Ok(if negative {
        (n as i64).wrapping_neg()
    } else {
        n as i64
    })
}

fn integers<T>(text: &str, narrow: impl Fn(i64) -> T) -> Result<Vec<T>, InvalidNumber> {
    let mut values = Vec::with_capacity(capacity(text));
    let mut words = tokens(text);
    while let Some(token) = words.next() {
        let negative = token.starts_with('-');
        let digits = match token.strip_prefix(['+', '-']) {
            // Whitespace between the sign and the magnitude is accepted.
            Some("") => words.next().unwrap_or(""),
            Some(s) => s,
            None => token,
        };
        values.push(narrow(integer(digits, negative)?));
    }
    if values.is_empty() && !text.is_empty() {
        values.push(narrow(0));
    }
    Ok(values)
}

pub fn indices(text: &str) -> Result<Vec<i32>, InvalidNumber> {
    integers(text, |x| x as i32)
}
pub fn sizes(text: &str) -> Result<Vec<i64>, InvalidNumber> {
    integers(text, |x| x)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn decimal_bits() {
        let v = floats(" -0. .5\t+3.e2\n5e-324 -nan(label) -INF ").unwrap();
        assert_eq!(v[0].to_bits(), (-0f64).to_bits());
        assert_eq!(v[1..3], [0.5, 300.]);
        assert_eq!(v[3].to_bits(), 1);
        assert_eq!(v[4].to_bits(), f64::NAN.to_bits());
        assert_eq!(v[5], f64::NEG_INFINITY);
    }
    #[test]
    fn signed_tables() {
        assert_eq!(
            indices("+ 1 -2 2147483648 4294967296 -").unwrap(),
            [1, -2, i32::MIN, 0, 0]
        );
        assert_eq!(
            sizes("-9223372036854775808 -9223372036854775809 18446744073709551616").unwrap(),
            [i64::MIN, i64::MAX, i64::MAX]
        );
    }
    #[test]
    fn empty_and_invalid() {
        assert!(indices("").unwrap().is_empty());
        assert!(floats("").unwrap().is_empty());
        assert_eq!(floats("\t ").unwrap(), [-1.]);
        assert_eq!(sizes(" \r\n").unwrap(), [0]);
        for value in ["1,2", "1\u{a0}2", "1e", "--1", "0x2", "1_2"] {
            assert_eq!(floats(value), Err(InvalidNumber));
            assert_eq!(indices(value), Err(InvalidNumber));
        }
    }
}
