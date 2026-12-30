//! On-disk session names. The readable prefix may collide, the hash covers the
//! complete key including the base URL.
use sha2::{Digest, Sha256};

pub(super) fn file_name(prefix: &str, ident: &[u8]) -> String {
    let mut name = String::with_capacity(62);
    let mut replacing = false;
    for c in prefix.bytes() {
        if name.len() == 40 || c == b'|' {
            break;
        }
        if c.is_ascii_alphanumeric() || matches!(c, b'_' | b'.' | b'-') {
            name.push(c as char);
            replacing = false;
        } else if !replacing {
            name.push('_');
            replacing = true;
        }
    }
    let digest = Sha256::digest(ident);
    name.push('-');
    for &byte in &digest[..8] {
        const HEX: &[u8] = b"0123456789abcdef";
        name.push(HEX[(byte >> 4) as usize] as char);
        name.push(HEX[(byte & 15) as usize] as char);
    }
    name.push_str(".json");
    name
}

pub(super) const POLLS: usize = 100;
pub(super) const INTERVAL: f64 = 0.02;

pub(super) fn folder(pid: &str, stamp: &str, attempt: u64) -> String {
    if attempt == 0 {
        format!("{pid}_{stamp}")
    } else {
        format!("{pid}_{stamp}_{attempt}")
    }
}

/// A cache hit includes an explicit decision against using data. Disk
/// arbitration only applies when the worker inherited a session.
pub(super) fn lookup(cached: bool, shared: bool) -> &'static str {
    if cached {
        "cached"
    } else if shared {
        "disk"
    } else {
        "missing"
    }
}

/// The tests' model of the loser's wait, not the code that runs: the loop that
/// ships is in session_put (server/pagesdata.py), so that no thread sleeps under
/// a Rust frame, and takes POLLS and INTERVAL from PIN_RETRY. Its own tests are
/// in server/tests/test_sessionpins_port.py.
/// A competing worker may have created the file exclusively and still be
/// writing it. A complete negative decision ends the wait just like a manifest.
#[cfg(test)]
pub(super) fn await_winner<T, E>(
    mut read: impl FnMut() -> Result<Option<T>, E>,
    mut sleep: impl FnMut(f64) -> Result<(), E>,
) -> Result<Option<T>, E> {
    for _ in 0..POLLS {
        if let Some(winner) = read()? {
            return Ok(Some(winner));
        }
        sleep(INTERVAL)?;
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::{await_winner, file_name};
    #[test]
    fn a_negative_pin_finishes_the_wait() {
        let mut reads = [None, None, Some(None::<String>)].into_iter();
        let mut sleeps = Vec::new();
        let got = await_winner(
            || reads.next().ok_or("extra read"),
            |delay| {
                sleeps.push(delay);
                Ok(())
            },
        );
        assert_eq!(got, Ok(Some(None)));
        assert_eq!(sleeps, [0.02, 0.02]);
    }

    #[test]
    fn incomplete_record_times_out() {
        let mut waits = 0;
        let result = await_winner(
            || Ok::<_, ()>(None::<()>),
            |_| {
                waits += 1;
                Ok(())
            },
        );
        assert_eq!(result, Ok(None));
        assert_eq!(waits, 100);
    }

    #[test]
    fn known_names() {
        assert_eq!(file_name("", b""), "-e3b0c44298fc1c14.json");
        assert_eq!(file_name("abc", b"abc"), "abc-ba7816bf8f01cfea.json");
    }

    #[test]
    fn coalesce_before_truncating_and_hash_the_url() {
        let prefix = format!("ä /_€..-{}|host", "a".repeat(40));
        let first = file_name(&prefix, prefix.as_bytes());
        assert!(first.starts_with(&format!("___..-{}-", "a".repeat(34))));
        assert_ne!(first, file_name(&prefix, format!("{prefix}2").as_bytes()));
    }
}
