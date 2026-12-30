//! Literal text for the outside-game Linux consent window. Never put the
//! affirmative word in the entry itself. Arguments are passed without a shell.
//! Use Unicode code points here, including Linux surrogate-escaped path bytes.
mod classes;
use super::space;

const WIDTH: usize = 90;
const DASH: u32 = b'-' as u32;
const BLANK: u32 = b' ' as u32;
const LF: u32 = b'\n' as u32;
pub const ORDER: [&str; 2] = ["zenity", "kdialog"];

fn contains(ranges: &[(u32, u32)], c: u32) -> bool {
    let i = ranges.partition_point(|&(_, end)| end < c);
    ranges.get(i).is_some_and(|&(start, _)| start <= c)
}

fn word(c: u32) -> bool {
    if c < 128 {
        (c as u8).is_ascii_alphanumeric() || c == b'_' as u32
    } else {
        contains(classes::ALNUM, c)
    }
}

fn letter(c: u32) -> bool {
    word(c)
        && if c < 128 {
            !(c as u8).is_ascii_digit()
        } else {
            !contains(classes::DECIMAL, c)
        }
}

// A run of two or more dashes between words forms its own chunk.
fn dash_end(line: &[u32], i: usize) -> Option<usize> {
    if i == 0 || line[i] != DASH || line.get(i + 1) != Some(&DASH) {
        return None;
    }
    let prev = line[i - 1];
    if !word(prev) && !char::from_u32(prev).is_some_and(|c| "!\"'&.,?".contains(c)) {
        return None;
    }
    let mut end = i + 2;
    while line.get(end) == Some(&DASH) {
        end += 1;
    }
    line.get(end).copied().is_some_and(word).then_some(end)
}

fn hyphen(line: &[u32], i: usize) -> bool {
    let alpha = |index| line.get(index).copied().is_some_and(letter);
    i >= 2
        && alpha(i - 1)
        && (alpha(i - 2) || (i >= 3 && line[i - 2] == DASH && alpha(i - 3)))
        && alpha(i + 1)
        && (alpha(i + 2) || (line.get(i + 2) == Some(&DASH) && alpha(i + 3)))
}

fn chunks(line: &[u32]) -> Vec<&[u32]> {
    let mut parts = Vec::new();
    let mut i = 0;
    while i < line.len() {
        let start = i;
        if line[i] == BLANK {
            while line.get(i) == Some(&BLANK) {
                i += 1;
            }
        } else if let Some(end) = dash_end(line, i) {
            i = end;
        } else {
            i += 1;
            while i < line.len() && line[i] != BLANK {
                if line[i] == DASH {
                    if hyphen(line, i) {
                        i += 1;
                        break;
                    }
                    if dash_end(line, i).is_some() {
                        break;
                    }
                }
                i += 1;
            }
        }
        parts.push(&line[start..i]);
    }
    parts
}

fn blank(chunk: &[u32]) -> bool {
    chunk.iter().all(|&c| char::from_u32(c).is_some_and(space))
}

fn fill(raw: &[u32], out: &mut Vec<u32>) {
    let mut line = Vec::with_capacity(raw.len());
    let mut column = 0;
    for &c in raw {
        match c {
            9 => {
                let n = 8 - column % 8;
                line.resize(line.len() + n, BLANK);
                column += n;
            }
            13 => {
                line.push(BLANK);
                column = 0;
            }
            _ => {
                line.push(if matches!(c, 11 | 12) { BLANK } else { c });
                column += 1;
            }
        }
    }
    let mut parts = chunks(&line);
    let mut rest = &mut parts[..];
    let mut written = false;
    let mut row = Vec::new();
    while !rest.is_empty() {
        if written && blank(rest[0]) {
            rest = &mut rest[1..];
        }
        row.clear();
        let mut room = WIDTH;
        while let Some(&part) = rest.first() {
            if part.len() > room {
                break;
            }
            row.push(part);
            room -= part.len();
            rest = &mut rest[1..];
        }
        if let Some(&long) = rest.first().filter(|p| p.len() > WIDTH) {
            // A chunk too long for any line fills this line's remainder.
            let at = long[..room]
                .iter()
                .rposition(|&c| c == DASH)
                .filter(|&i| long[..i].iter().any(|&c| c != DASH))
                .map_or(room, |i| i + 1);
            row.push(&long[..at]);
            rest[0] = &long[at..];
        }
        if row.last().is_some_and(|part| blank(part)) {
            row.pop();
        }
        if !row.is_empty() {
            if written {
                out.push(LF);
            }
            written = true;
            for part in &row {
                out.extend_from_slice(part);
            }
        }
    }
}

pub fn message(text: &[u32]) -> Vec<u32> {
    let mut out = Vec::with_capacity(text.len());
    for (i, line) in text.split(|&c| c == LF).enumerate() {
        if i > 0 {
            out.push(LF);
        }
        fill(line, &mut out);
    }
    out
}

#[derive(Debug, PartialEq)]
pub enum Arg<'a> {
    Title,
    Text(Vec<u32>),
    Literal(&'a str),
}

pub fn command<'a>(
    tool: &str,
    timeout: bool,
    limit: &'a str,
    body: &[u32],
) -> Option<Vec<Arg<'a>>> {
    use Arg::*;
    let kde = match tool {
        "zenity" => false,
        "kdialog" => true,
        _ => return None,
    };
    let mnemonic = if kde { b'&' } else { b'_' };
    let mut escaped = Vec::with_capacity(body.len());
    for &c in body {
        if c == b'\\' as u32 || c == mnemonic as u32 {
            escaped.push(c);
        }
        escaped.push(if kde && c == b'<' as u32 {
            '‹' as u32
        } else {
            c
        });
    }
    let mut args = Vec::new();
    if kde {
        if timeout {
            args.extend([Literal("timeout"), Literal(limit)]);
        }
        args.extend([
            Literal("kdialog"),
            Literal("--title"),
            Title,
            Literal("--inputbox"),
            Text(escaped),
            Literal(""),
        ]);
    } else {
        args.extend([
            Literal("zenity"),
            Literal("--entry"),
            Literal("--title"),
            Title,
            Literal("--text"),
            Text(escaped),
            Literal("--timeout"),
            Literal(limit),
        ]);
    }
    Some(args)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn wrap(s: &str) -> String {
        message(&s.chars().map(u32::from).collect::<Vec<_>>())
            .into_iter()
            .map(|c| char::from_u32(c).unwrap())
            .collect()
    }

    #[test]
    fn columns_and_indentation() {
        assert_eq!(wrap("\ta\rb\tç\n\n  d  "), "        a b       ç\n\n  d");
        assert_eq!(wrap(&" ".repeat(190)), "");
        assert_eq!(wrap(&"界".repeat(91)), format!("{}\n界", "界".repeat(90)));
        assert_eq!(message(&[0xdc80, 32, 32, 32]), vec![0xdc80]);
    }

    #[test]
    fn hyphens_and_dashes() {
        let lead = "a".repeat(86);
        for (tail, want) in [
            (" ab-cd", " ab-\ncd"),
            (" 11-22", "\n11-22"),
            (" éç-界字", " éç-\n界字"),
            (" x--abc", " x--\nabc"),
        ] {
            assert_eq!(wrap(&format!("{lead}{tail}")), format!("{lead}{want}"));
        }
        assert_eq!(
            wrap(&format!("abc-{}", "7".repeat(96))),
            format!("abc-\n{}\n{}", "7".repeat(90), "7".repeat(6))
        );
    }

    #[test]
    fn no_default_grant_or_markup() {
        use Arg::*;
        let points = |s: &str| s.chars().map(u32::from).collect::<Vec<_>>();
        let body = points("<&a_b\\c");
        let kde = command("kdialog", true, "75", &body).unwrap();
        assert_eq!(kde[0..2], [Literal("timeout"), Literal("75")]);
        assert_eq!(kde[6..], [Text(points("‹&&a_b\\\\c")), Literal("")]);
        assert_eq!(command("kdialog", false, "75", &body).unwrap(), kde[2..]);
        let zen = command("zenity", true, "75", &body).unwrap();
        assert_eq!(zen[5], Text(points("<&a__b\\\\c")));
        assert!(!zen.contains(&Literal("--entry-text")));
        assert!(command("other", true, "75", &body).is_none());
    }
}
