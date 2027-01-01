//! Numeric transforms from the local traffic configurations. Only the two
//! known stock substitutions are recognized. Never evaluate JBeam code.
pub type Point = [f64; 3];
#[derive(PartialEq, Debug)]
pub enum Error {
    Number(String),
    MissingAxle,
}

// Unicode 15.0 decimal zeros outside ASCII, pinned to the source reader.
// These are the code points >= 128 with unicodedata.decimal(c, None) == 0.
// Each starts a contiguous run of ten digits, including the math alphabets.
const ZEROS: &[u32] = &[
    0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66, 0xde6,
    0xe50, 0xed0, 0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90, 0x1b50,
    0x1bb0, 0x1c40, 0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0, 0xff10,
    0x104a0, 0x10d30, 0x11066, 0x110f0, 0x11136, 0x111d0, 0x112f0, 0x11450, 0x114d0, 0x11650,
    0x116c0, 0x11730, 0x118e0, 0x11950, 0x11c50, 0x11d50, 0x11da0, 0x11f50, 0x16a60, 0x16ac0,
    0x16b50, 0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e950,
    0x1fbf0,
];
fn digit(c: char) -> Option<char> {
    if c.is_ascii() {
        return c.is_ascii_digit().then_some(c);
    }
    let n = c as u32;
    let i = ZEROS.partition_point(|&x| x <= n);
    char::from_digit(n - ZEROS[i.checked_sub(1)?], 10)
}

fn number(raw: &str) -> Result<f64, Error> {
    let invalid = || Error::Number(raw.to_owned());
    if raw.is_ascii() && !raw.contains('_') {
        return raw.parse().map_err(|_| invalid());
    }
    let mut normalized = String::with_capacity(raw.len());
    let mut after_separator = false;
    for c in raw.chars() {
        if let Some(d) = digit(c) {
            normalized.push(d);
            after_separator = false;
        } else if after_separator {
            return Err(invalid());
        } else if c == '_' {
            if !normalized.as_bytes().last().is_some_and(u8::is_ascii_digit) {
                return Err(invalid());
            }
            after_separator = true;
        } else {
            normalized.push(c);
        }
    }
    if after_separator {
        return Err(invalid());
    }
    normalized.parse().map_err(|_| invalid())
}

fn space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}
fn value(text: &str) -> Option<&str> {
    Some(
        text.trim_start_matches(space)
            .strip_prefix(':')?
            .trim_start_matches(space),
    )
}

// Keep searching when an earlier occurrence has an invalid delimiter.
fn fields<'a, 'b>(text: &'a str, key: &'b str) -> impl Iterator<Item = &'a str> + 'b
where
    'a: 'b,
{
    text.match_indices('"')
        .filter_map(move |(i, _)| value(text[i + 1..].strip_prefix(key)?.strip_prefix('"')?))
}

fn component(body: &str, key: &str, default: f64) -> Result<f64, Error> {
    for token in fields(body, key) {
        let token = token.strip_prefix('"').unwrap_or(token);
        let end = token
            .find(|c| matches!(c, '"' | ',' | '}') || space(c))
            .unwrap_or(token.len());
        if end == 0 {
            continue;
        }
        let raw = &token[..end];
        // The van spells its rear offset as a literal plus a zero adjustment.
        let raw = raw
            .strip_prefix("$=")
            .and_then(|s| s.strip_suffix("+0.0"))
            .unwrap_or(raw);
        if raw == "$roamerBumperOffset" {
            return Ok(0.0);
        }
        return number(raw);
    }
    Ok(default)
}

/// First flat object and first matching component per axis.
pub fn vector(row: &str, key: &str, default: f64) -> Result<Point, Error> {
    for field in fields(row, key) {
        let Some(rest) = field.strip_prefix('{') else {
            continue;
        };
        let Some(end) = rest.find(['{', '}']) else {
            break;
        };
        if rest.as_bytes()[end] != b'}' {
            continue;
        }
        let body = &rest[..end];
        return Ok([
            component(body, "x", default)?,
            component(body, "y", default)?,
            component(body, "z", default)?,
        ]);
    }
    Ok([default; 3])
}

/// Stock uses a narrower grammar for the adjustment than for nodeMove.
/// The last valid token wins even if it appears before the suspension tag.
pub fn stock(section: &str) -> Result<Vec<(char, Point)>, Error> {
    let mut hubs = Vec::new();
    for (axle, tag, key) in [
        ('F', "\"simple_traffic_suspension_F_", "\"$suspFHubOffset"),
        ('R', "\"simple_traffic_suspension_R_", "\"$suspRHubOffset"),
    ] {
        let Some(start) = section.find(tag) else {
            continue;
        };
        let mut offsets = [None; 2];
        for (i, _) in section.match_indices(key) {
            let rest = &section[i + key.len()..];
            let axis = if rest.starts_with("X\"") {
                0
            } else if rest.starts_with("Z\"") {
                1
            } else {
                continue;
            };
            let Some(raw) = value(&rest[2..]) else {
                continue;
            };
            let len = raw
                .find(|c| !matches!(c, '.' | '-') && digit(c).is_none())
                .unwrap_or(raw.len());
            if len > 0 {
                offsets[axis] = Some(&raw[..len]);
            }
        }
        if let [Some(dx), Some(dz)] = offsets {
            let [x, y, z] = vector(&section[start..], "nodeMove", 0.)?;
            hubs.push((axle, [x + number(dx)?, y, z + number(dz)?]));
        }
    }
    Ok(hubs)
}

/// Inspect the original sections in chassis order without joining a copy.
/// Search the front first so a bad front value precedes a missing rear.
pub fn agent(sections: &[&str], model: &str) -> Result<[Point; 2], Error> {
    let hub = |axle: char| {
        let tag = format!("\"{model}_suspension_{axle}\"");
        let line = sections
            .iter()
            .flat_map(|s| {
                s.split([
                    '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}',
                    '\u{2029}',
                ])
            })
            .find(|s| s.contains(&tag) && s.contains("\"nodeOffset\""))
            .ok_or(Error::MissingAxle)?;
        vector(line, "nodeOffset", 0.)
    };
    Ok([hub('F')?, hub('R')?])
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn literals_and_missing_axes() {
        let v = vector(
            r#""pos":{{}},"pos":{"x":"$=-0.0+0.0","x":8,"z":"$roamerBumperOffset"}"#,
            "pos",
            1.,
        )
        .unwrap();
        assert!(v[0].is_sign_negative());
        assert_eq!(v, [-0., 1., 0.]);
        assert_eq!(number("٢_５.3e-1"), Ok(2.53));
        for raw in ["1__2", "1_", "1_.0", "$=2+1"] {
            assert_eq!(number(raw), Err(Error::Number(raw.into())));
        }
    }
    #[test]
    fn last_adjustment_first_move() {
        let s = r#""$suspFHubOffsetX":9, "simple_traffic_suspension_F_1", "nodeMove":{"x":3}, "$suspFHubOffsetX":-.25, "$suspFHubOffsetZ":1e9"#;
        assert_eq!(stock(s).unwrap(), [('F', [2.75, 0., 1.])]);
        assert!(stock(&s.replace("OffsetZ", "Other")).unwrap().is_empty());
    }
    #[test]
    fn agent_rows_do_not_cross_lines() {
        let a = "\"a_suspension_F\"\n\"nodeOffset\":{\"x\":3}";
        let b="\"a_suspension_F\" \"nodeOffset\":{\"x\":1}\u{85}\"a_suspension_R\" \"nodeOffset\":{\"z\":2}";
        assert_eq!(agent(&[a], "a"), Err(Error::MissingAxle));
        assert_eq!(agent(&[a, b], "a").unwrap(), [[1., 0., 0.], [0., 0., 2.]]);
    }
}
