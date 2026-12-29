//! Read-only launch observations. Nothing here changes game settings or files.
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;
use std::time::UNIX_EPOCH;

const UPDATED: &[u8] = b"Mods will be disabled after updating";
const DISABLED: &[u8] = b"Mods disabled by setting disableModsAfterUpdate";
const BATCH: usize = 64 * 1024;

// Search only the bytes written since the last poll. Carry an overlap across
// internal reads, so a marker split at a batch boundary is still recognized.
fn scan(mut reader: impl Read) -> io::Result<(u64, bool)> {
    let overlap = UPDATED.len().max(DISABLED.len()) - 1;
    let mut buffer = vec![0; BATCH + overlap];
    let mut keep = 0;
    let mut read = 0;
    loop {
        let n = match reader.read(&mut buffer[keep..keep + BATCH]) {
            Ok(0) => return Ok((read, false)),
            Ok(n) => n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        };
        read += n as u64;
        let end = keep + n;
        let data = &buffer[..end];
        for (i, &b) in data.iter().enumerate() {
            if b == b'M' && (data[i..].starts_with(UPDATED) || data[i..].starts_with(DISABLED)) {
                return Ok((read, true));
            }
        }
        keep = end.min(overlap);
        buffer.copy_within(end - keep..end, 0);
    }
}

/// Inspect each burst once, without tailing stale logs from a previous run.
pub fn poll(root: &Path, since: f64, pos: u64) -> io::Result<(u64, bool)> {
    let path = root.join("beamng.log");
    let meta = path.metadata()?;
    let timestamp = match meta.modified()?.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_secs_f64(),
        Err(e) => -e.duration().as_secs_f64(),
    };
    if timestamp < since || meta.len() == pos {
        return Ok((pos, false));
    }
    let mut file = File::open(path)?;
    let start = if file.metadata()?.len() < pos { 0 } else { pos };
    file.seek(SeekFrom::Start(start))?;
    let (read, found) = scan(file)?;
    Ok((start + read, found))
}

fn whitespace(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

/// The first status line belongs to this launch if its Unix timestamp is
/// within the existing three-second allowance. Match enginepatches.classify.
pub fn status<'a>(
    text: &'a str,
    since: Option<f64>,
    parse: impl FnOnce(&str) -> Option<f64>,
) -> Option<(&'static str, &'a str)> {
    let line = text
        .split([
            '\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
            '\u{2029}',
        ])
        .next()?;
    let (head, message) = line.split_once(':')?;
    let token = head.split(whitespace).find(|s| !s.is_empty())?;
    let timestamp = token
        .parse::<i64>()
        .ok()
        .map(|v| v as f64)
        .or_else(|| parse(token))?;
    if since.is_some_and(|start| timestamp < start - 3.) {
        return None;
    }
    let message = message.trim_matches(whitespace);
    let lower = message.to_lowercase();
    let state = if [
        "half applied",
        "not applied",
        "could not be patched",
        "no thread",
    ]
    .iter()
    .any(|s| lower.contains(s))
        || lower.starts_with("stopped")
    {
        "failed"
    } else if lower.starts_with("off") {
        "off"
    } else if ["applied", "ready", "stock", "installed", "already applied"]
        .iter()
        .any(|s| lower.starts_with(s))
    {
        "on"
    } else {
        "failed"
    };
    Some((state, message))
}

pub fn row(
    name: &str,
    state: &str,
    msg: Option<&str>,
    enabled: bool,
) -> (&'static str, Option<String>) {
    if !enabled {
        let mut text = format!("{name}: off (not switched on)");
        if state == "failed" {
            text.push_str("; the patch says: ");
            text.push_str(msg.unwrap_or("None"));
        }
        ("row", Some(text))
    } else if state == "failed" {
        ("problem", msg.map(str::to_owned))
    } else {
        ("row", Some(format!("{name}: {state}")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn marker_survives_every_internal_split() {
        for marker in [UPDATED, DISABLED] {
            for i in 0..marker.len() {
                let mut data = vec![0; BATCH - i];
                data.extend_from_slice(marker);
                assert!(scan(&data[..]).unwrap().1);
            }
        }
    }
    #[test]
    fn exact_offset_without_a_marker() {
        let data = vec![b'x'; BATCH * 3 + 1];
        assert_eq!(scan(&data[..]).unwrap(), (data.len() as u64, false));
    }
    #[test]
    fn first_line_only_with_stale_cutoff() {
        let read = |s| status(s, Some(100.), |_| None);
        assert_eq!(read("96: installed\n100: ready"), None);
        assert_eq!(
            read("97: installed\r\n100: stopped"),
            Some(("on", "installed"))
        );
        assert_eq!(
            read("99: READY but no thread"),
            Some(("failed", "READY but no thread"))
        );
        assert_eq!(
            row("cloudctl", "failed", Some("not applied"), false).0,
            "row"
        );
    }
}
