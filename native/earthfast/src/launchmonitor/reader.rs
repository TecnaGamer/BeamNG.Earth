//! One-shot startup diagnostics and a continuous console follow use different
//! boundaries. A diagnostic is a byte window. The follower finishes each line.
use super::core::TAIL_BYTES;
use std::fs::{File, OpenOptions};
use std::io::{self, BufRead};
use std::path::Path;

pub fn open(path: &Path) -> io::Result<File> {
    let mut opts = OpenOptions::new();
    opts.read(true);
    #[cfg(windows)]
    {
        // As with the launcher's CRT stream, allow concurrent writers but
        // keep rotation from replacing a log while it is being followed.
        use std::os::windows::fs::OpenOptionsExt;
        opts.share_mode(1 | 2); // FILE_SHARE_READ | FILE_SHARE_WRITE
    }
    opts.open(path)
}

pub fn tail_start(end: u64) -> u64 {
    end.saturating_sub(TAIL_BYTES as u64)
}

pub fn complete_tail(bytes: &[u8], start: u64) -> &[u8] {
    // Never interpret an arbitrary suffix of a long line as a bind marker.
    if start == 0 {
        bytes
    } else if let Some(i) = bytes.iter().position(|&b| b == b'\n') {
        &bytes[i + 1..]
    } else {
        &[]
    }
}

// Match a text stream with universal newlines and readlines(hint). The hint
// counts decoded characters, including one per line ending. Keep the same
// open reader across empty batches so a live server can append after EOF.
pub fn batch(reader: &mut impl BufRead, bytes: &mut Vec<u8>) -> io::Result<()> {
    // A traceback can include one enormous line. Do not pin that allocation
    // while waiting for the next write, potentially for the whole session.
    if bytes.capacity() > 2 * TAIL_BYTES {
        *bytes = Vec::new();
    } else {
        bytes.clear();
    }
    let mut start = 0;
    let mut chars = 0;
    loop {
        let chunk = reader.fill_buf()?;
        if chunk.is_empty() {
            return Ok(());
        }
        let Some(i) = chunk.iter().position(|b| matches!(b, b'\r' | b'\n')) else {
            bytes.extend_from_slice(chunk);
            let n = chunk.len();
            reader.consume(n);
            continue;
        };
        let cr = chunk[i] == b'\r';
        bytes.extend_from_slice(&chunk[..i]);
        reader.consume(i + 1);
        if cr && reader.fill_buf()?.first() == Some(&b'\n') {
            reader.consume(1);
        }
        let line = &bytes[start..];
        chars += if line.is_ascii() {
            line.len()
        } else {
            String::from_utf8_lossy(line).chars().count()
        };
        bytes.push(b'\n');
        chars += 1;
        if chars > TAIL_BYTES {
            return Ok(());
        }
        start = bytes.len();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::BufReader;

    #[test]
    fn a_partial_first_line_cannot_signal_readiness() {
        let marker = b"earthd listening on 127.0.0.1:47613 running";
        assert_eq!(complete_tail(marker, tail_start(TAIL_BYTES as u64)), marker);
        assert!(complete_tail(marker, tail_start(TAIL_BYTES as u64 + 1)).is_empty());
        assert_eq!(complete_tail(b"suffix\r\nnext\xFF", 1), b"next\xFF");
        assert_eq!(tail_start(1u64 << 33), (1u64 << 33) - TAIL_BYTES as u64);
    }

    #[test]
    fn newlines_across_buffer_boundaries_and_partial_utf8() {
        for capacity in 1..8 {
            let mut stream = BufReader::with_capacity(capacity, &b"1\r\n2\r3\n4\r\r\n\xe2\x82"[..]);
            let mut bytes = Vec::new();
            batch(&mut stream, &mut bytes).unwrap();
            assert_eq!(String::from_utf8_lossy(&bytes), "1\n2\n3\n4\n\n\u{fffd}");
            batch(&mut stream, &mut bytes).unwrap();
            assert!(bytes.is_empty());
        }
    }

    #[test]
    fn batch_finishes_the_line_past_the_character_hint() {
        let mut data = "雪".repeat(TAIL_BYTES - 1).into_bytes();
        data.extend_from_slice(b"\r\nlast\rnext");
        let mut stream = BufReader::new(data.as_slice());
        let mut bytes = Vec::new();
        batch(&mut stream, &mut bytes).unwrap();
        assert!(bytes.ends_with(b"\nlast\n"));
        assert_eq!(
            String::from_utf8_lossy(&bytes).chars().count(),
            TAIL_BYTES + 5
        );
        batch(&mut stream, &mut bytes).unwrap();
        assert_eq!(bytes, b"next");
        assert!(bytes.capacity() <= 2 * TAIL_BYTES);
    }
}
