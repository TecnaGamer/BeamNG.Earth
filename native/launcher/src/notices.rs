//! Launcher notices. The first line of each banner is blank and the total
//! width, including the launcher's indentation, is 80 columns.
pub const RULE: &str =
    "  ==============================================================================";
pub const MULTIPLAYER: &[&str] = &[
    "",
    RULE,
    "  BeamNG.Earth is not like a normal BeamNG mod: it needs this app running",
    "  next to the game. If something is not working in multiplayer, it is almost",
    "  certainly a BeamNG.Earth problem, not a BeamMP one: ask on the TGForever",
    "  Discord above, and do NOT contact the BeamMP team or open BeamMP support",
    "  tickets about it.",
    "  BeamNG.Earth servers are in the \"BeamNG.Earth\" tab of BeamMP's server browser.",
    RULE,
];

/// Plain, whitespace-separated words need no regular expressions or copied
/// substrings. Delegate hyphenation, long words and unusual whitespace to the
/// existing text library, so its wrapping and error behavior stay intact.
pub fn plain_lines(text: &str, width: usize) -> Option<Vec<&str>> {
    if text.is_empty() {
        return Some(Vec::new());
    }
    if text.starts_with(' ')
        || text.ends_with(' ')
        || text.contains("  ")
        || !text
            .bytes()
            .all(|c| (b' '..=b'~').contains(&c) && c != b'-')
    {
        return None;
    }
    let mut lines = Vec::new();
    let mut start = 0;
    let mut offset = 0;
    for word in text.split(' ') {
        if word.len() > width {
            return None;
        }
        let end = offset + word.len();
        if end - start > width {
            lines.push(&text[start..offset - 1]);
            start = offset;
        }
        offset = end + 1;
    }
    lines.push(&text[start..]);
    Some(lines)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn multiplayer_width() {
        assert_eq!(RULE.len(), 80);
        assert!(MULTIPLAYER.iter().all(|line| line.len() <= 80));
        assert_eq!(MULTIPLAYER[1], MULTIPLAYER[MULTIPLAYER.len() - 1]);
    }
    #[test]
    fn exact_boundary() {
        assert_eq!(
            plain_lines("one two three four", 7).unwrap(),
            ["one two", "three", "four"]
        );
        assert_eq!(plain_lines("x", 1).unwrap(), ["x"]);
        assert!(plain_lines("", 1).unwrap().is_empty());
    }
    #[test]
    fn preserve_library_special_cases() {
        for text in ["a-b", "abcde", "a  b", " a", "z ", "\ta", "a\nb", "地图"] {
            assert!(plain_lines(text, 4).is_none(), "{text}");
        }
    }
    #[test]
    fn no_word_loss() {
        let text = "lower memory preset for the game and world server";
        for width in 6..90 {
            let lines = plain_lines(text, width).unwrap();
            assert!(lines.iter().all(|line| line.len() <= width));
            assert_eq!(lines.join(" "), text);
        }
    }
}
