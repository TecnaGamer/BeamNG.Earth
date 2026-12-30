//! Typed path handling shared with the launcher settings page.
pub fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub fn typed(input: &str) -> &str {
    input
        .trim_matches(space)
        .trim_matches('"')
        .trim_matches('\'')
        .trim_matches(space)
}

// The original reset command accepts double quotes only. In particular,
// 'default' can still denote an actual folder.
pub fn reset(input: &str, cache: bool) -> bool {
    let value = input.trim_matches(space).trim_matches('"');
    (cache && value.is_empty()) || value.eq_ignore_ascii_case("default")
}

pub fn drive_relative(path: &str, letter: impl FnOnce(char) -> bool) -> bool {
    let mut chars = typed(path).chars();
    let Some(first) = chars.next() else {
        return false;
    };
    chars.next() == Some(':') && !matches!(chars.next(), Some('\\' | '/')) && letter(first)
}

pub fn drive_message(input: &str) -> String {
    let p = typed(input);
    let drive = &p[..p.find(':').unwrap_or_default()];
    format!("{p} has no \\ or / after the drive letter, so Windows would put it in the current folder (were the backslashes removed by the terminal?). Write it with / (e.g. {drive}:/games/beamng-cache) or in quotes")
}
