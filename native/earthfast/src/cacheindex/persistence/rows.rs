//! Borrow row fields from the UTF-8 text read by the platform I/O adapter.

pub(super) fn fields(row: &str) -> Option<(&str, &str, &str)> {
    let (ts, tail) = row.split_once('\t')?;
    let (size, key) = tail.split_once('\t')?;
    Some((ts, size, key))
}

pub(super) fn bad_segments(key: &str) -> bool {
    key.split('/').any(|s| matches!(s, "" | "." | ".."))
}

// A saved integer time with <= 15 decimal digits is represented exactly by binary64.
// Other spellings, signs (including -0), and arbitrary precision use the host converters.
pub(super) fn small_uint(s: &str) -> Option<u64> {
    if s.is_empty() || s.len() > 15 {
        return None;
    }
    let mut n = 0;
    for b in s.bytes() {
        if !b.is_ascii_digit() {
            return None;
        }
        n = n * 10 + u64::from(b - b'0');
    }
    Some(n)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_key() {
        assert_eq!(
            fields("1\t23\timagery/λ\tmap.jpg"),
            Some(("1", "23", "imagery/λ\tmap.jpg"))
        );
        assert_eq!(fields("\t\t"), Some(("", "", "")));
        assert_eq!(fields("42\t3"), None);
        for s in ["", "/a", "x/", "x//a", "x/./z", "x/..", "../x"] {
            assert!(bad_segments(s));
        }
        for s in ["x", "x/.csv", "x/...", "x/世界"] {
            assert!(!bad_segments(s));
        }
    }
    #[test]
    fn numbers() {
        assert_eq!(small_uint("000"), Some(0));
        assert_eq!(small_uint("999999999999999"), Some(999_999_999_999_999));
        for s in [
            "1_000",
            "",
            "-0",
            "NaN",
            "+25",
            " 0",
            "1.5",
            "１２",
            "9999999999999999",
        ] {
            assert_eq!(small_uint(s), None);
        }
    }
}
