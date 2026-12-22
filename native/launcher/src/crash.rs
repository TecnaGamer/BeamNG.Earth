//! Privacy-preserving crash labels for the world server's stop message.
//! Only fixed names can leave the classifier. Never copy a traceback payload,
//! path, thread name or an unknown exception from the player's log.
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;

pub const TAIL: usize = 64 * 1024;

pub fn ntstatus(code: u32) -> Option<&'static str> {
    match code {
        0xc0000005 => Some("access violation (Windows)"),
        0xc00000fd => Some("stack overflow (Windows)"),
        0xc0000409 => Some("fast fail (Windows)"),
        0xc0000017 => Some("out of memory (Windows)"),
        0xc0000374 => Some("heap corruption (Windows)"),
        0xc000013a => Some("stopped by Ctrl+C (Windows)"),
        _ => None,
    }
}

/// Read one preceding byte to tell a complete header from a clipped line.
/// Keep the same read bound even if a concurrent writer grows the log.
pub fn tail(path: &Path) -> io::Result<Vec<u8>> {
    let mut file = File::open(path)?;
    let end = file.seek(SeekFrom::End(0))?;
    let start = end.saturating_sub(TAIL as u64);
    let offset = start.saturating_sub(1);
    file.seek(SeekFrom::Start(offset))?;
    let count = TAIL + usize::from(start > 0);
    let mut bytes = Vec::with_capacity((end - offset) as usize + 1);
    file.take(count as u64).read_to_end(&mut bytes)?;
    if start > 0 {
        let after = bytes
            .iter()
            .position(|&b| b == b'\n')
            .map_or(bytes.len(), |i| i + 1);
        bytes.drain(..after);
    }
    Ok(bytes)
}

fn windows(kind: &str) -> &'static str {
    match kind {
        "access violation" => "access violation (Windows)",
        "stack overflow" => "stack overflow (Windows)",
        "int divide by zero" => "int divide by zero (Windows)",
        "float divide by zero" => "float divide by zero (Windows)",
        "float overflow" => "float overflow (Windows)",
        "page error" => "page error (Windows)",
        "in page error" => "in page error (Windows)",
        "illegal instruction" => "illegal instruction (Windows)",
        _ => kind
            .strip_prefix("code 0x")
            .filter(|s| s.len() == 8 && s.bytes().all(|c| c.is_ascii_hexdigit()))
            .and_then(|s| u32::from_str_radix(s, 16).ok())
            .and_then(ntstatus)
            .unwrap_or("unrecognised Windows exception"),
    }
}

fn python_fatal(kind: &str) -> String {
    match kind {
        "Segmentation fault"
        | "Aborted"
        | "Bus error"
        | "Floating-point exception"
        | "Floating point exception"
        | "Illegal instruction" => format!("Python fatal error: {kind}"),
        _ => "Python fatal error".into(),
    }
}

const TRACEBACK: &str = "Traceback (most recent call last):";
const UNNAMED: &str = "Python traceback (exception not named)";

/// The embedded interpreter's built-in exception names come from its adapter.
/// The other accepted class names form a closed list, including both NumPy spellings.
fn traceback(name: Option<&str>, builtin: impl FnOnce(&str) -> bool) -> String {
    let Some(name) = name else {
        return UNNAMED.into();
    };
    match name {
        "MemoryError" => "out of memory (Python MemoryError)".into(),
        "numpy.core._exceptions._ArrayMemoryError"
        | "numpy._core._exceptions._ArrayMemoryError" => {
            "out of memory (Python _ArrayMemoryError)".into()
        }
        "pyarrow.lib.ArrowMemoryError" => "out of memory (Python ArrowMemoryError)".into(),
        "duckdb.OutOfMemoryException" => "out of memory (Python OutOfMemoryException)".into(),
        "sqlite3.OperationalError"
        | "sqlite3.DatabaseError"
        | "sqlite3.IntegrityError"
        | "sqlite3.ProgrammingError"
        | "urllib.error.URLError"
        | "urllib.error.HTTPError"
        | "http.client.HTTPException"
        | "ssl.SSLError"
        | "json.decoder.JSONDecodeError"
        | "struct.error"
        | "zlib.error"
        | "duckdb.IOException"
        | "duckdb.InvalidInputException"
        | "duckdb.InternalException"
        | "pyarrow.lib.ArrowInvalid" => format!("Python traceback ({name})"),
        _ if builtin(name) => format!("Python traceback ({name})"),
        _ => UNNAMED.into(),
    }
}

fn is_panic(line: &str, decimal: &impl Fn(&str) -> bool) -> bool {
    let Some(rest) = line.strip_prefix("thread '") else {
        return false;
    };
    rest.match_indices("' ").any(|(pos, _)| {
        let suffix = &rest[pos + 2..];
        suffix.starts_with("panicked at")
            || suffix.strip_prefix('(').is_some_and(|s| {
                let end = s.find(|c: char| !c.is_numeric()).unwrap_or(s.len());
                s[end..].starts_with(") panicked at") && decimal(&s[..end])
            })
    })
}

fn line_break(c: char) -> bool {
    matches!(
        c,
        '\r' | '\n' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

fn strip_space(c: char) -> bool {
    c.is_whitespace() || c == '\u{1f}'
}

/// Scan in reverse and retain just the first unindented exception candidate
/// below a traceback. No array of all the lines and no traceback slice copies.
pub fn classify(
    data: &[u8],
    builtin: impl FnOnce(&str) -> bool,
    decimal: impl Fn(&str) -> bool,
) -> Option<String> {
    let text = String::from_utf8_lossy(data);
    let mut candidate = None;
    for raw in text.rsplit(line_break) {
        let line = raw.trim_end_matches(strip_space);
        if line.is_empty() || line.starts_with(strip_space) {
            continue;
        }
        if line.starts_with(TRACEBACK) {
            return Some(traceback(candidate, builtin));
        }
        if let Some(kind) = line.strip_prefix("Windows fatal exception:") {
            return Some(windows(kind.trim_start_matches(strip_space)).into());
        }
        if let Some(kind) = line.strip_prefix("Fatal Python error:") {
            return Some(python_fatal(kind.trim_start_matches(strip_space)));
        }
        if is_panic(line, &decimal) {
            return Some("Rust panic".into());
        }
        if line
            .strip_prefix("memory allocation of ")
            .and_then(|s| s.split_once(" bytes failed"))
            .is_some_and(|(size, _)| decimal(size))
        {
            return Some("out of memory (Rust allocation failed)".into());
        }
        if line.starts_with("fatal runtime error:") {
            return Some("Rust fatal runtime error".into());
        }
        if line
            .get(..11)
            .is_some_and(|p| p.eq_ignore_ascii_case("fatal error"))
            && !line[11..].starts_with(|c: char| c == '_' || c.is_alphanumeric())
        {
            return Some("fatal error".into());
        }
        if !line.starts_with("Traceback (")
            && !line.starts_with("During handling of the above exception")
            && !line.starts_with("The above exception was the direct cause")
        {
            candidate = Some(
                line.split_once(':')
                    .map_or(line, |(name, _)| name.trim_end_matches(strip_space)),
            );
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    fn label(s: &str) -> Option<String> {
        classify(
            s.as_bytes(),
            |name| name == "ValueError",
            |s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()),
        )
    }
    #[test]
    fn untrusted_text_never_reaches_labels() {
        assert_eq!(
            label("Windows fatal exception: code 0xC0000005 extra").as_deref(),
            Some("unrecognised Windows exception")
        );
        assert_eq!(
            label("Fatal Python error: Aborted extra").as_deref(),
            Some("Python fatal error")
        );
        assert_eq!(
            label(&format!("{TRACEBACK}\nPrivateNameError: detail")).as_deref(),
            Some(UNNAMED)
        );
        assert_eq!(label("2026-11-12 ERROR world: fatal error"), None);
    }
    #[test]
    fn final_traceback_wins_and_uses_first_class() {
        let text=format!("thread 'private' (47) panicked at x\n{TRACEBACK}\n    detail\nValueError: data\nKeyError\n");
        assert_eq!(
            label(&text).as_deref(),
            Some("Python traceback (ValueError)")
        );
        assert_eq!(
            label("thread 'private' (47) panicked at x").as_deref(),
            Some("Rust panic")
        );
    }
    #[test]
    fn fixed_oom_labels() {
        for package in ["numpy.core", "numpy._core"] {
            assert_eq!(
                label(&format!(
                    "{TRACEBACK}\r\n{package}._exceptions._ArrayMemoryError: x"
                ))
                .as_deref(),
                Some("out of memory (Python _ArrayMemoryError)")
            );
        }
        assert_eq!(
            label("memory allocation of 42 bytes failed for a file").as_deref(),
            Some("out of memory (Rust allocation failed)")
        );
    }
}
