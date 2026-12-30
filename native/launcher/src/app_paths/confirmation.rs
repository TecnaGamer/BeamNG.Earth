//! Permission prompts are separate from file choosers. In particular, a
//! successful exit alone must never grant permission.
use super::space;

fn broken(message: &str) -> bool {
    if message.is_empty() {
        return false;
    }
    // The earlier Unicode case-insensitive patterns used ASCII literals.
    // These four extra characters also match ASCII letters in those patterns.
    let folded: String = message
        .chars()
        .map(|c| match c {
            'İ' | 'ı' => 'i',
            'ſ' => 's',
            'K' => 'k',
            c => c.to_ascii_lowercase(),
        })
        .collect();
    if [
        "error while loading shared libraries",
        "symbol lookup error",
        "cannot open display",
        "failed to open display",
        "could not connect to display",
    ]
    .iter()
    .any(|s| folded.contains(s))
    {
        return true;
    }
    // A version name may span lines, but ends at the first single quote.
    let mut rest = folded.as_str();
    while let Some((before, after)) = rest.split_once('\'') {
        if before.contains("version `") && after.starts_with(" not found") {
            return true;
        }
        rest = after;
    }
    false
}

/// None tells the caller to try another tool. A broken desktop tool can
/// report the same exit code as Cancel, or even print a positive answer.
pub fn answer(
    tool: &str,
    code: i64,
    stdout: &[u8],
    stderr: &[u8],
    allow: &str,
) -> Option<&'static str> {
    if broken(&String::from_utf8_lossy(stderr)) {
        return None;
    }
    let output = String::from_utf8_lossy(stdout);
    let text = output.trim_matches(space);
    match (tool, code) {
        ("powershell", 0) => match text {
            "Yes" => Some("yes"),
            "No" => Some("no"),
            "Timeout" => Some("timeout"),
            _ => None,
        },
        ("zenity" | "kdialog", 0) => Some(if text.eq_ignore_ascii_case(allow) {
            "yes"
        } else {
            "no"
        }),
        ("zenity" | "kdialog", 1) => Some("no"),
        ("zenity", 5) | ("kdialog", 124) => Some("timeout"),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn diagnostic_beats_positive_answer() {
        for warning in [
            "ſymbol looKup error",
            "Failed to open display :0",
            "version `a\nb' not found",
            "version `' NOT FOUND",
        ] {
            assert_eq!(
                answer("zenity", 0, b"allow", warning.as_bytes(), "allow"),
                None
            );
        }
        assert!(!broken("version `a'b' not found"));
        assert!(!broken("version `a not found"));
    }
    #[test]
    fn tool_specific_tokens_and_codes() {
        let ask = |tool, code, s: &[u8]| answer(tool, code, s, b"", "allow");
        assert_eq!(ask("powershell", 0, b"yes"), None);
        assert_eq!(ask("powershell", 1, b"Yes"), None);
        assert_eq!(ask("powershell", 0, b"Yes\r\n"), Some("yes"));
        assert_eq!(ask("kdialog", 5, b"allow"), None);
        assert_eq!(ask("zenity", 124, b"allow"), None);
        assert_eq!(ask("zenity", 0, b"\x1cALLOW\x1f"), Some("yes"));
        assert_eq!(ask("zenity", 0, b"allow\xff"), Some("no"));
        assert_eq!(ask("other", 0, b"allow"), None);
    }
}
