//! Read-only game and Steam discovery. Parse a borrowed INI one line at
//! a time, preserving the original spelling and duplicate-key write order.

fn whitespace(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

fn line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r'
            | '\u{b}'
            | '\u{c}'
            | '\u{1c}'
            | '\u{1d}'
            | '\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

pub fn utf8(raw: &[u8]) -> Option<&str> {
    let text = std::str::from_utf8(raw).ok()?;
    Some(text.strip_prefix('\u{feff}').unwrap_or(text))
}

pub fn entries(text: &str) -> impl Iterator<Item = (&str, &str)> {
    text.split(line_break).filter_map(|line| {
        let line = line.trim_start_matches(whitespace);
        if line.starts_with([';', '#', '[']) {
            return None;
        }
        let (key, value) = line.split_once('=')?;
        Some((
            key.trim_end_matches(whitespace),
            value.trim_matches(whitespace),
        ))
    })
}

pub fn steam_running(output: &[u8]) -> bool {
    // Tasklist's quoted ASCII image name can be matched without decoding
    // or lowercasing the entire listing, even with unrelated invalid bytes.
    const NAME: &[u8] = b"\"steam.exe\"";
    output
        .windows(NAME.len())
        .any(|s| s.eq_ignore_ascii_case(NAME))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bom_is_only_removed_from_valid_utf8() {
        assert_eq!(utf8(b"\xef\xbb\xbfA=B"), Some("A=B"));
        assert_eq!(utf8(b"\xef\xbb\xbfA=\xe9"), None);
        assert_eq!(utf8("\u{feff}\u{feff}k=v".as_bytes()), Some("\u{feff}k=v"));
    }
    #[test]
    fn comments_and_duplicate_keys() {
        let s = "  ;x=y\r\n #a=b\n [x=y]\n k = value \r\nv =a=b\nk=two\n=空";
        assert_eq!(
            entries(s).collect::<Vec<_>>(),
            [("k", "value"), ("v", "a=b"), ("k", "two"), ("", "空")]
        );
    }
    #[test]
    fn splitlines_and_whitespace() {
        for separator in [
            '\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
            '\u{2029}',
        ] {
            let s = format!("\u{1f}α=β{separator} x= y \u{1f}");
            assert_eq!(entries(&s).collect::<Vec<_>>(), [("α", "β"), ("x", "y")]);
        }
    }
    #[test]
    fn only_the_quoted_executable_matches() {
        assert!(steam_running(b"\xff\"STEAM.Exe\",\"123\""));
        assert!(!steam_running(b"\"steam.exe.1\""));
        assert!(!steam_running(b"steam.exe"));
        assert!(!steam_running(b"\"xsteam.exe\""));
    }
}
