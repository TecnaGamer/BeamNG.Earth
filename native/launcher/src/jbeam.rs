//! Read the rest-state mesh subset used for traffic. This is deliberately
//! a line scanner, not an evaluator for JBeam expressions.
mod word;

fn word(c: char) -> bool {
    if c.is_ascii() {
        c == '_' || c.is_ascii_alphanumeric()
    } else {
        word::BOUNDS.partition_point(|&x| x <= c as u32) % 2 == 1
    }
}
fn trim(s: &str) -> &str {
    s.trim_start_matches(|c: char| c.is_whitespace() || matches!(c, '\x1c'..='\x1f'))
}
fn quoted(s: &str) -> Option<(&str, &str)> {
    s.strip_prefix('"')?.split_once('"')
}

// Even inside a quoted string, the original indexer strips comments.
// An unterminated block opener is literal. Later line comments still apply.
fn uncomment(mut rest: &str) -> String {
    let mut out = String::with_capacity(rest.len());
    let mut no_end = false;
    while let Some(i) = rest.find('/') {
        out.push_str(&rest[..i]);
        rest = &rest[i + 1..];
        if let Some(line) = rest.strip_prefix('/') {
            rest = &line[line.find(['\n', '\r']).unwrap_or(line.len())..];
            continue;
        }
        if !no_end {
            if let Some(block) = rest.strip_prefix('*') {
                if let Some((_, tail)) = block.split_once("*/") {
                    rest = tail;
                    continue;
                }
                no_end = true;
            }
        }
        out.push('/');
    }
    out.push_str(rest);
    out
}

/// None selects the built-in simple_traffic definitions. Keep duplicates
/// in encounter order for last-definition-wins indexing across ZIP members.
pub fn sections(text: &str, family: Option<&str>) -> Vec<(String, String)> {
    let text = uncomment(text);
    let prefix = family.map(|s| format!("{s}_"));
    let mut parts = Vec::new();
    let mut previous = None;
    let mut pos = 0;
    for line in text.split_inclusive('\n') {
        let start = pos;
        pos += line.len();
        let Some((name, _)) = quoted(line.trim_start_matches([' ', '\t'])) else {
            continue;
        };
        let suffix = match &prefix {
            None => name.strip_prefix("simple_traffic"),
            Some(p) => name
                .strip_prefix("agent_traffic_")
                .or_else(|| name.strip_prefix(p))
                .filter(|s| !s.is_empty()),
        };
        if !suffix.is_some_and(|s| s.chars().all(|c| word(c) || c == '-')) {
            continue;
        }
        // Whitespace on either side of the colon can cross lines.
        let head = &text[start..].trim_start_matches([' ', '\t'])[name.len() + 2..];
        let Some(tail) = trim(head)
            .strip_prefix(':')
            .and_then(|s| trim(s).strip_prefix('{'))
        else {
            continue;
        };
        if let Some((key, offset)) = previous.take() {
            parts.push((key, text[offset..start].to_owned()));
        }
        previous = Some((name.to_owned(), text.len() - tail.len()));
    }
    if let Some((key, offset)) = previous {
        parts.push((key, text[offset..].to_owned()));
    }
    parts
}

pub fn defaults<'a>(body: &'a str, family: &str) -> Vec<(&'a str, &'a str)> {
    let prefix = format!("{family}_");
    body.match_indices('[')
        .filter_map(|(i, _)| {
            let (slot, rest) = quoted(trim(&body[i + 1..]))?;
            let suffix = slot.strip_prefix(&prefix)?;
            let (value, _) = quoted(trim(trim(rest).strip_prefix(',')?))?;
            (!suffix.is_empty()
                && suffix.chars().all(word)
                && !value.is_empty()
                && value.chars().all(word))
            .then_some((slot, value))
        })
        .collect()
}

/// Return the selected configuration indices and static wheel substitutions.
pub fn slots(names: &[&str], model: Option<&str>) -> Vec<(usize, Option<char>)> {
    let skip = if model.is_some() {
        "licenseplate"
    } else {
        "passenger"
    };
    let prefix = format!("{}_wheels_", model.unwrap_or("simple_traffic"));
    names
        .iter()
        .enumerate()
        .filter_map(|(i, s)| {
            if s.contains(skip) {
                return None;
            }
            let axle = match s.strip_prefix(&prefix) {
                Some("F") => Some('F'),
                Some("R") => Some('R'),
                _ => None,
            };
            Some((i, axle))
        })
        .collect()
}

fn mesh<'a>(line: &'a str, prefix: &str, stock: bool) -> Option<&'a str> {
    let (name, tail) = quoted(trim(trim(line).strip_prefix('[')?))?;
    let suffix = name.strip_prefix(prefix)?;
    if (stock && suffix.is_empty())
        || !suffix.chars().all(|c| word(c) || matches!(c, '.' | '-'))
        || name.ends_with("_dmg")
        || name.ends_with("_damaged")
    {
        return None;
    }
    trim(trim(tail).strip_prefix(',')?)
        .starts_with('[')
        .then_some(name)
}

pub type Row<'a> = (&'a str, Option<char>, &'a str);

/// Preserve the entire original line for downstream pose extraction.
/// Props and deform groups outside a flexbodies list are not visible parts.
pub fn meshes<'a>(
    sections: &[(Option<char>, &'a str)],
    family: Option<&str>,
    hubs: bool,
) -> Result<Vec<Row<'a>>, &'static str> {
    let prefix = format!("{}_", family.unwrap_or("traffic"));
    let mut rows = Vec::new();
    for &(axle, section) in sections {
        const KEY: &str = "\"flexbodies\"";
        for (i, _) in section.match_indices(&KEY[..KEY.len() - 1]) {
            if !section[i..].starts_with(KEY) {
                continue;
            }
            let Some(block) = trim(&section[i + KEY.len()..])
                .strip_prefix(':')
                .and_then(|s| trim(s).strip_prefix('['))
            else {
                continue;
            };
            let mut depth = 1i64;
            for line in block.split([
                '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}',
                '\u{2029}',
            ]) {
                for b in line.bytes() {
                    match b {
                        b'[' => depth += 1,
                        b']' => depth -= 1,
                        _ => {}
                    }
                }
                if depth <= 0 {
                    break;
                }
                if let Some(name) = mesh(line, &prefix, family.is_none()) {
                    rows.push((name, axle, line));
                }
            }
        }
    }
    if family.is_some() {
        if !rows
            .iter()
            .any(|(name, _, _)| matches!(name.strip_prefix(&prefix), Some("body" | "cab")))
        {
            return Err("missing body");
        }
        for wheel in ['F', 'R'] {
            if !rows.iter().any(|(_, axle, _)| *axle == Some(wheel)) {
                return Err("missing static wheels");
            }
        }
    } else if !hubs || rows.is_empty() {
        return Err("missing chassis or suspension offsets");
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn repeated_heads() {
        let s = "  \"simple_traffic_cab\"\n : /*h*/ {A//line\r\n\"simple_traffic_cab\":{B";
        assert_eq!(
            sections(s, None),
            [
                ("simple_traffic_cab".into(), "A\r\n".into()),
                ("simple_traffic_cab".into(), "B".into())
            ]
        );
        assert_eq!(uncomment("a/**/b/*open//line\n"), "ab/*open\n");
        assert!(word('二') && word('²') && !word('\u{345}'));
    }
    #[test]
    fn parked_wheels_and_defaults() {
        assert_eq!(
            slots(
                &[
                    "passenger",
                    "simple_traffic_wheels_F",
                    "simple_traffic_wheels_F2"
                ],
                None
            ),
            [(1, Some('F')), (2, None)]
        );
        assert_eq!(
            defaults(
                r#"["van_trunk","van_big"],["van_trunk","van_old"],["van_side",""]"#,
                "van"
            ),
            [("van_trunk", "van_big"), ("van_trunk", "van_old")]
        );
    }
    #[test]
    fn only_visible() {
        let s="\"flexbodies\":[\n[\"traffic_ā\",[]]\r[\"traffic_ā_dmg\",[]]\n]\n[\"traffic_prop\",[]]";
        assert_eq!(
            meshes(&[(None, s)], None, true).unwrap(),
            [("traffic_ā", None, "[\"traffic_ā\",[]]")]
        );
        assert_eq!(meshes(&[(None, s)], Some("car"), true), Err("missing body"));
    }
}
