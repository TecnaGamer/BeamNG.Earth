//! Read-only Mapterhorn misses for offline workers. Fetcher.miss_alive
//! retains a remembered miss while the host cannot be contacted.
use std::{
    fs,
    io::{self, Read},
    path::Path,
};

const MAX_INDEX: u64 = 256 * 1024;

/// A line is committed by its newline. New writes append, including
/// zero timestamps that clear a row. Avoid building the whole column map.
fn recorded(data: &[u8], row: i64) -> bool {
    let Some(end) = data.iter().rposition(|&b| b == b'\n') else {
        return false;
    };
    for line in data[..end].rsplit(|&b| b == b'\n') {
        let mut fields = line
            .split(|c| c.is_ascii_whitespace() || *c == 11)
            .filter(|f| !f.is_empty());
        let (Some(y), Some(t), None) = (fields.next(), fields.next(), fields.next()) else {
            continue;
        };
        let (Ok(y), Ok(t)) = (std::str::from_utf8(y), std::str::from_utf8(t)) else {
            continue;
        };
        // Python accepts decimal separators between digits. Be careful
        // not to overlook a later tombstone in a noncanonical record.
        fn decimal(s: &str) -> std::borrow::Cow<'_, str> {
            if s.contains('_')
                && s.as_bytes().iter().enumerate().all(|(i, &b)| {
                    b != b'_'
                        || (i > 0
                            && s.as_bytes()[i - 1].is_ascii_digit()
                            && s.as_bytes().get(i + 1).is_some_and(u8::is_ascii_digit))
                })
            {
                s.replace('_', "").into()
            } else {
                s.into()
            }
        }
        if decimal(y).parse::<i64>().ok() != Some(row) {
            continue;
        }
        if let Ok(stamp) = decimal(t).parse::<f64>() {
            if (0.0..1e11).contains(&stamp) {
                return stamp != 0.;
            }
        }
    }
    false
}

fn column(index: &Path, row: i64) -> io::Result<bool> {
    let meta = match fs::metadata(index) {
        Ok(m) => m,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e),
    };
    if !meta.is_file() || meta.len() > MAX_INDEX {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut buf = Vec::with_capacity(meta.len() as usize);
    fs::File::open(index)?
        .take(MAX_INDEX + 1)
        .read_to_end(&mut buf)?;
    if buf.len() as u64 != meta.len() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(recorded(&buf, row))
}

/// Missing local bytes alone prove nothing. Never apply miss evidence
/// to a damaged or unreadable original, or outside its own release.
pub(in crate::elevation) fn offline(root: &Path, path: &Path, row: i64) -> bool {
    if !matches!(path.try_exists(), Ok(false)) {
        return false;
    }
    let Some(dir) = path.parent() else {
        return false;
    };
    match column(&dir.join("_misses"), row) {
        Ok(true) => true,
        Err(_) => false,
        Ok(false) => {
            matches!(root.join("_misses_migrated").try_exists(), Ok(false))
                && path.with_extension("404").is_file()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn last_complete_valid_record_wins() {
        assert!(!recorded(b"7 1", 7));
        assert!(recorded(b"7 1\n7 0", 7));
        assert!(recorded(b"7 1\n7 1e11\n7 NaN\n7 -1\n7 0 2\n\xff\n8 0\n", 7));
        assert!(!recorded(b"7 1\n+07 -0.0\r\n", 7));
        assert!(!recorded(b"71 12\n7_1 0_0\n", 71));
        assert!(recorded(b" 7\t1.5e+9\r\n8 0\n", 7));
    }
}
