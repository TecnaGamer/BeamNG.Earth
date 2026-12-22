//! Console rendering shared by the launcher and server.
pub fn width(columns: usize) -> usize {
    columns.saturating_sub(2).clamp(11, 4096)
}

/// Wrap complete option groups, keeping any forwarded arguments on the last line.
pub fn usage(
    program: &str,
    columns: usize,
    options: impl Iterator<Item = String>,
    remainder: bool,
) -> String {
    let max = width(columns);
    let mut line = format!("usage: {program}");
    let mut position = line.chars().count();
    let indent = if position * 4 <= max * 3 {
        position + 1
    } else {
        7
    };
    let mut wrapped = false;
    for group in std::iter::once("[-h]".to_owned()).chain(options) {
        if position + 1 + group.len() > max {
            line.push('\n');
            line.push_str(&" ".repeat(indent));
            position = indent;
            wrapped = true;
        } else {
            line.push(' ');
            position += 1;
        }
        line.push_str(&group);
        position += group.len();
    }
    if !remainder {
        line.push('\n');
        return line;
    }
    if wrapped || position + 4 > max {
        line.push('\n');
        line.push_str(&" ".repeat(indent));
    } else {
        line.push(' ');
    }
    line.push_str("...\n");
    line
}

// The option descriptions are ASCII. English compounds can wrap at a
// hyphen between alphabetic runs. Keep dates and values like L-1 intact.
fn chunks(word: &str) -> impl Iterator<Item = usize> + '_ {
    let bytes = word.as_bytes();
    word.match_indices('-')
        .filter_map(move |(i, _)| {
            if i >= 2
                && i + 2 < bytes.len()
                && bytes[i - 2..i].iter().all(u8::is_ascii_alphabetic)
                && bytes[i + 1..i + 3].iter().all(u8::is_ascii_alphabetic)
            {
                Some(i + 1)
            } else {
                None
            }
        })
        .chain(std::iter::once(word.len()))
}

pub fn paragraph(out: &mut String, text: &str, indent: usize, max: usize) {
    let width = max.saturating_sub(indent).max(11);
    let mut pos = 0;
    let newline = |out: &mut String| {
        out.push('\n');
        out.push_str(&" ".repeat(indent));
    };
    for word in text.split_whitespace() {
        let mut space = pos > 0;
        let mut offset = 0;
        let ends = chunks(word);
        for end in ends {
            let mut chunk = &word[offset..end];
            offset = end;
            while !chunk.is_empty() {
                let room = width.saturating_sub(pos + usize::from(space));
                if chunk.len() <= room {
                    if space {
                        out.push(' ');
                        pos += 1;
                    }
                    out.push_str(chunk);
                    pos += chunk.len();
                    space = false;
                    break;
                }
                // A path or identifier wider than an entire line starts in
                // the remaining space, preferring even a numeric hyphen.
                if chunk.len() > width && space && pos + 1 == width {
                    // An oversized token is split after reserving its
                    // separator even if no letter fits on this line.
                    out.push(' ');
                }
                if chunk.len() > width && room > 0 {
                    let limit = chunk.floor_char_boundary(room);
                    let end = chunk[..limit]
                        .rfind('-')
                        .filter(|&i| i > 0 && !chunk[..i].bytes().all(|b| b == b'-'))
                        .map_or(limit, |i| i + 1);
                    if end > 0 {
                        if space {
                            out.push(' ');
                        }
                        out.push_str(&chunk[..end]);
                        chunk = &chunk[end..];
                    }
                }
                newline(out);
                pos = 0;
                space = false;
            }
        }
    }
    out.push('\n');
}

pub fn row(out: &mut String, name: &str, description: &str, max: usize) {
    let indent = max.saturating_sub(20).clamp(4, 24);
    out.push_str("  ");
    out.push_str(name);
    if description.is_empty() {
        out.push('\n');
        return;
    }
    if name.len() + 4 > indent {
        out.push('\n');
        out.push_str(&" ".repeat(indent));
    } else {
        out.push_str(&" ".repeat(indent - name.len() - 2));
    }
    paragraph(out, description, indent, max)
}
