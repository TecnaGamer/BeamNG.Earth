//! Streaming decoder for the cache's append-only tile miss journal.
//! Only a newline commits a record. The common writer emits unsigned decimal
//! IDs and integral Unix seconds. Unusual spellings need Python's full grammar.
#[derive(Debug, PartialEq)]
pub(super) enum Row<'a> {
    Set(u64, u64),
    Clear(u64),
    Numeric(&'a [u8], &'a [u8]),
}
pub(super) fn unsigned(word: &[u8]) -> Option<u64> {
    // Longer inputs can exceed the interpreter's integer conversion limit.
    if word.len() > 19 || word.is_empty() {
        return None;
    }
    let mut n = 0;
    for &b in word {
        if !b.is_ascii_digit() {
            return None;
        }
        n = n * 10 + u64::from(b - b'0');
    }
    Some(n)
}
pub(super) fn rows(data: &[u8], max_t: f64) -> impl Iterator<Item = Row<'_>> {
    let end = data.iter().rposition(|&b| b == b'\n').unwrap_or(0);
    data[..end].split(|&b| b == b'\n').filter_map(move |line| {
        let mut words = line
            .split(|&b| b == b' ' || (9..=13).contains(&b))
            .filter(|s| !s.is_empty());
        let y = words.next()?;
        let time = words.next()?;
        if words.next().is_some() {
            return None;
        }
        match (unsigned(y), unsigned(time)) {
            (Some(id), Some(t)) if (t as f64) < max_t => Some(if t == 0 {
                Row::Clear(id)
            } else {
                Row::Set(id, t)
            }),
            (Some(_), Some(_)) => None,
            _ => Some(Row::Numeric(y, time)),
        }
    })
}
#[cfg(test)]
mod tests {
    use super::{rows, unsigned, Row::*};
    #[test]
    fn no_partial_record() {
        assert_eq!(
            rows(b"7 1\n7 0\n8 9", 1e11).collect::<Vec<_>>(),
            [Set(7, 1), Clear(7)]
        );
        assert_eq!(rows(b"1 2", 1e11).count(), 0);
    }
    #[test]
    fn limits_and_spacing() {
        assert_eq!(
            rows(
                b"\t007\x0b9\x0c\r\n1 2 3\n0 100000000000\n9 99999999999\n",
                1e11
            )
            .collect::<Vec<_>>(),
            [Set(7, 9), Set(9, 99999999999)]
        );
        assert_eq!(unsigned(b"9999999999999999999"), Some(9999999999999999999));
        assert_eq!(unsigned(b"00000000000000000001"), None);
    }
    #[test]
    fn retains_unusual_numbers() {
        assert_eq!(
            rows(b"+7 1_0.0\n8 -0\n", 1e11).collect::<Vec<_>>(),
            [Numeric(b"+7", b"1_0.0"), Numeric(b"8", b"-0")]
        );
    }
}
