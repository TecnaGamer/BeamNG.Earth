//! Launcher catalog decisions, separate from the JSON reader, console and dialogs.
use std::collections::{BTreeMap, BTreeSet};

fn tag_shape(value: &str) -> bool {
    let mut parts = value.split('-');
    let main = parts.next().unwrap_or("");
    (2..=3).contains(&main.len())
        && main.bytes().all(|c| c.is_ascii_alphabetic())
        && parts.all(|s| (2..=8).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_alphanumeric()))
}

/// The *raw* name builds a file path. Never normalize away a slash or suffix.
/// Four-letter device names like COM1 are already excluded by the grammar.
pub fn file_tag(raw: &str) -> bool {
    tag_shape(raw)
        && !matches!(
            raw.to_ascii_lowercase().as_str(),
            "con" | "prn" | "aux" | "nul"
        )
}

fn whitespace(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

fn normalize(s: &str) -> Option<String> {
    let s = s
        .trim_matches(whitespace)
        .split(['.', '@'])
        .next()?
        .replace('_', "-")
        .to_lowercase();
    tag_shape(&s).then_some(s)
}

/// Explicitly registered tags win over aliases. A generic alias can select
/// a default region but cannot supply missing text to a sibling region.
pub fn chain(language: &str, files: &[(String, Vec<String>)]) -> Vec<String> {
    let mut names = BTreeMap::new();
    for (raw, _) in files {
        names.insert(raw.to_ascii_lowercase(), raw);
    }
    for (raw, aliases) in files {
        for alias in aliases.iter().filter_map(|a| normalize(a)) {
            names.entry(alias).or_insert(raw);
        }
    }
    let mut out = Vec::new();
    if let Some(tag) = normalize(language) {
        let mut part = tag.as_str();
        loop {
            if let Some(&raw) = names.get(part) {
                if out.is_empty() || raw.eq_ignore_ascii_case(part) {
                    out.push(raw.clone());
                }
            }
            let Some((parent, _)) = part.rsplit_once('-') else {
                break;
            };
            part = parent;
        }
    }
    if !out.iter().any(|s| s == "en") {
        out.push("en".to_owned())
    }
    out
}

fn forbidden(c: char) -> bool {
    matches!(c, '\0'..='\t'|'\u{b}'..='\u{1f}'|'\u{7f}'..='\u{9f}'|'\u{2028}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
}

// A run of whitespace must never scroll a disclosure off the console.
// Check the rendered prompt too, since arguments may introduce new lines.
fn fits(key: &str, text: &str) -> bool {
    let (limit, lines) = match key {
        "launcher.update.prompt" | "launcher.multiplayer.installChoices" => (120, 0),
        _ => (400, 6),
    };
    let (mut blanks, mut breaks, mut total) = (0, 0, 0);
    for (i, c) in text.chars().enumerate() {
        if i >= limit || forbidden(c) {
            return false;
        }
        if whitespace(c) {
            blanks += 1;
            if c == '\n' {
                breaks += 1;
                total += 1;
            }
            if blanks >= 40 || breaks >= 3 || total > lines {
                return false;
            }
        } else {
            blanks = 0;
            breaks = 0;
        }
    }
    true
}

/// All accepted templates have balanced braces and simple named fields.
fn field(s: &str) -> Option<(&str, &str)> {
    let (name, tail) = s.split_once('}')?;
    let mut chars = name.bytes();
    if !chars.next()?.is_ascii_alphabetic()
        || !chars.all(|b| b == b'_' || b.is_ascii_alphanumeric())
        || tail.contains('}')
    {
        return None;
    }
    Some((name, tail))
}

pub fn parameters<'a>(key: &str, text: &'a str) -> Option<BTreeSet<&'a str>> {
    if !fits(key, text) || text.trim().is_empty() {
        return None;
    }
    let mut parts = text.split('{');
    if parts.next()?.contains('}') {
        return None;
    }
    parts.map(|p| field(p).map(|(name, _)| name)).collect()
}

pub fn launcher_key(key: &str) -> bool {
    key.starts_with("launcher.") || key.starts_with("enginePatch.")
}

/// Validate English first. A damaged English entry cannot authorize a
/// localized question, even if its translated text looks reasonable.
pub fn choose<'a>(
    key: &str,
    english: &'a str,
    candidates: impl Iterator<Item = &'a str>,
) -> Option<&'a str> {
    let names = parameters(key, english)?;
    for candidate in candidates {
        if parameters(key, candidate).as_ref() == Some(&names) {
            return Some(candidate);
        }
    }
    Some(english)
}

pub fn disclosure(text: &str, key: &str, expected: &str) -> bool {
    parameters(key, text).is_some_and(|p| p.is_empty())
        && text
            .split_whitespace()
            .eq(expected.split(whitespace).filter(|s| !s.is_empty()))
}

/// Only the original template is scanned. A brace in a replacement is data.
pub fn render<E>(
    text: &str,
    mut value: impl FnMut(&str) -> Result<Option<String>, E>,
) -> Result<String, E> {
    let mut pieces = text.split('{');
    let mut out = String::with_capacity(text.len());
    out.push_str(pieces.next().unwrap_or_default());
    for part in pieces {
        let Some((name, tail)) = field(part) else {
            return Ok("—".to_string());
        };
        if let Some(s) = value(name)? {
            out.extend(s.chars().map(|c| if forbidden(c) { '?' } else { c }));
        } else {
            out.push('—')
        }
        out.push_str(tail);
    }
    Ok(out)
}

// Character classification is supplied by the host. Rust's Alphabetic
// property includes combining marks that are not letters to CPython.
pub fn question(
    key: &str,
    template: &str,
    required: &BTreeSet<String>,
    letter: impl Fn(char) -> bool,
) -> bool {
    let Some(names) = parameters(key, template) else {
        return false;
    };
    if names.len() != required.len() || !names.iter().all(|&name| required.contains(name)) {
        return false;
    }
    let mut pieces = template.split('{');
    pieces.next().unwrap_or_default().chars().any(&letter)
        || pieces.any(|p| field(p).is_some_and(|(_, tail)| tail.chars().any(&letter)))
}

pub fn readable(key: &str, text: &str, alnum: impl Fn(char) -> bool) -> bool {
    fits(key, text) && text.trim() != key && text.chars().any(alnum)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn explicit_parent_not_sibling() {
        let mut files = vec![
            ("pt-BR".into(), vec!["pt".into()]),
            ("pt-PT".into(), vec![]),
        ];
        assert_eq!(chain("PT_pt.UTF-8", &files), ["pt-PT", "en"]);
        assert_eq!(chain("pt-ao", &files), ["pt-BR", "en"]);
        files.push(("pt".into(), vec![]));
        assert_eq!(chain("pt-PT", &files), ["pt-PT", "pt", "en"]);
        for raw in ["../en", "pt_BR", "cOn", "de.", "com1"] {
            assert!(!file_tag(raw))
        }
    }
    #[test]
    fn screen_and_names() {
        let key = "launcher.update.prompt";
        assert_eq!(
            choose(
                key,
                "OK {x}?",
                ["OK\n{x}", "{x} {y}", "はい {x}"].into_iter()
            ),
            Some("はい {x}")
        );
        assert!(parameters(key, &"あ".repeat(120)).is_some());
        assert!(parameters(key, &"あ".repeat(121)).is_none());
        for text in [
            "{x!}",
            "x}",
            "{{x}}",
            "x\n \n\u{2000}\n",
            "x\u{2069}",
            "x\t",
        ] {
            assert!(parameters("", text).is_none())
        }
        assert!(parameters("", &format!("x{}", " ".repeat(40))).is_none());
    }
    #[test]
    fn never_expand_twice() {
        let out = render::<()>("X {a} {a}", |_| Ok(Some("{a}\u{202e}".into()))).unwrap();
        assert_eq!(out, "X {a}? {a}?");
        let required = ["a".to_owned()].into_iter().collect();
        assert!(!question("", "{a} ?", &required, char::is_alphabetic));
        assert!(question("", "{a} 是?", &required, char::is_alphabetic));
        assert!(readable("", "Yes", char::is_alphanumeric));
        assert!(disclosure("English\nnotice", "", "English notice"));
    }
}
