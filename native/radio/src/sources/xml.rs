//! Iterative UTF-8 XML subset for YP and OPML. No DTD, external resources,
//! processing instructions, or CDATA. Attributes must be quoted.
use super::*;
use std::borrow::Cow;

pub(super) type Attributes<'a> = Vec<(&'a str, Cow<'a, str>)>;
pub(super) enum Event<'a> {
    Start(Attributes<'a>),
    Text(Cow<'a, str>),
    End,
}

fn space(c: char) -> bool {
    matches!(c, ' ' | '\t' | '\n' | '\r')
}

fn name<'a>(rest: &mut &'a str) -> Result<&'a str> {
    if !rest.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_') {
        return Err(ParseError::Malformed);
    }
    let n = rest
        .find(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, '_' | ':' | '.' | '-')))
        .unwrap_or(rest.len());
    if n > NAME_CAP {
        return Err(ParseError::Limit);
    }
    let (value, tail) = rest.split_at(n);
    *rest = tail;
    Ok(value)
}

fn xml_char(c: char) -> bool {
    c >= ' ' && !matches!(c, '\u{fffe}' | '\u{ffff}') || space(c)
}

fn numeric_entity(entity: &str) -> Option<(char, &str)> {
    let rest = entity.strip_prefix("&#")?;
    let (radix, rest) = rest.strip_prefix('x').map_or((10, rest), |hex| (16, hex));
    let (digits, tail) = rest.split_once(';')?;
    if digits.is_empty() || digits.len() > 7 || !digits.chars().all(|c| c.is_digit(radix)) {
        return None;
    }
    let c = char::from_u32(u32::from_str_radix(digits, radix).ok()?)?;
    xml_char(c).then_some((c, tail))
}

fn decode(s: &str) -> Result<Cow<'_, str>> {
    if s.len() > MAX_FIELD_BYTES {
        return Err(ParseError::Limit);
    }
    let Some(mut at) = s.find('&') else {
        return Ok(Cow::Borrowed(s));
    };
    let mut rest = s;
    let mut out = String::with_capacity(s.len());
    loop {
        let (literal, entity) = rest.split_at(at);
        out.push_str(literal);
        let (c, tail) = [
            ("&amp;", '&'),
            ("&lt;", '<'),
            ("&gt;", '>'),
            ("&quot;", '"'),
            ("&apos;", '\''),
        ]
        .iter()
        .find_map(|(key, c)| entity.strip_prefix(key).map(|tail| (*c, tail)))
        .or_else(|| numeric_entity(entity))
        .ok_or(ParseError::Malformed)?;
        out.push(c);
        rest = tail;
        if let Some(i) = tail.find('&') {
            at = i;
        } else {
            out.push_str(tail);
            break;
        }
    }
    Ok(Cow::Owned(out))
}

fn attributes<'a>(rest: &mut &'a str) -> Result<Attributes<'a>> {
    let mut attrs = Vec::new();
    while rest.starts_with(space) {
        *rest = rest.trim_start_matches(space);
        if rest.starts_with(['>', '/', '?']) {
            break;
        }
        if attrs.len() == MAX_FIELDS {
            return Err(ParseError::Limit);
        }
        let key = name(rest)?;
        if attrs.iter().any(|(k, _)| *k == key) {
            return Err(ParseError::Malformed);
        }
        *rest = rest
            .trim_start_matches(space)
            .strip_prefix('=')
            .ok_or(ParseError::Malformed)?
            .trim_start_matches(space);
        let quote = rest
            .chars()
            .next()
            .filter(|c| matches!(c, '\'' | '"'))
            .ok_or(ParseError::Malformed)?;
        *rest = rest.strip_prefix(quote).ok_or(ParseError::Malformed)?;
        let (value, tail) = rest.split_once(quote).ok_or(ParseError::Malformed)?;
        if value.contains('<') {
            return Err(ParseError::Malformed);
        }
        attrs.push((key, decode(value)?));
        *rest = tail;
    }
    Ok(attrs)
}

pub(super) fn walk<'a>(
    input: &'a [u8],
    cap: usize,
    mut emit: impl FnMut(&[&'a str], Event<'a>) -> Result<()>,
) -> Result<()> {
    let doc = utf8(input, cap)?;
    if !doc.chars().all(xml_char) {
        return Err(ParseError::Malformed);
    }
    let mut rest = doc.strip_prefix('\u{feff}').unwrap_or(doc);
    if let Some(tail) = rest.strip_prefix("<?xml") {
        rest = tail;
        let attrs = attributes(&mut rest)?;
        let mut attrs = attrs.iter().map(|(k, v)| (*k, v.as_ref())).peekable();
        if attrs.next() != Some(("version", "1.0")) {
            return Err(ParseError::Malformed);
        }
        if let Some(("encoding", v)) = attrs.peek() {
            if !v.eq_ignore_ascii_case("utf-8") {
                return Err(ParseError::Malformed);
            }
            attrs.next();
        }
        if let Some(("standalone", "yes" | "no")) = attrs.peek() {
            attrs.next();
        }
        if attrs.next().is_some() {
            return Err(ParseError::Malformed);
        }
        rest = rest.strip_prefix("?>").ok_or(ParseError::Malformed)?;
    }
    let mut path = Vec::new();
    let mut seen_root = false;
    while !rest.is_empty() {
        if let Some(tail) = rest.strip_prefix("<!--") {
            let (body, tail) = tail.split_once("-->").ok_or(ParseError::Malformed)?;
            if body.contains("--") || body.ends_with('-') {
                return Err(ParseError::Malformed);
            }
            rest = tail;
        } else if let Some(tail) = rest.strip_prefix("</") {
            rest = tail;
            let tag = name(&mut rest)?;
            rest = rest
                .trim_start_matches(space)
                .strip_prefix('>')
                .ok_or(ParseError::Malformed)?;
            if path.last() != Some(&tag) {
                return Err(ParseError::Malformed);
            }
            emit(&path, Event::End)?;
            path.pop();
        } else if let Some(tail) = rest.strip_prefix('<') {
            rest = tail;
            let tag = name(&mut rest)?;
            if path.len() == 16 {
                return Err(ParseError::Limit);
            }
            if path.is_empty() && std::mem::replace(&mut seen_root, true) {
                return Err(ParseError::Malformed);
            }
            path.push(tag);
            let attrs = attributes(&mut rest)?;
            emit(&path, Event::Start(attrs))?;
            if let Some(tail) = rest.strip_prefix("/>") {
                emit(&path, Event::End)?;
                path.pop();
                rest = tail;
            } else {
                rest = rest.strip_prefix('>').ok_or(ParseError::Malformed)?;
            }
        } else {
            let (value, tail) = rest.split_at(rest.find('<').unwrap_or(rest.len()));
            if value.contains("]]>") {
                return Err(ParseError::Malformed);
            }
            if path.is_empty() {
                if !value.chars().all(space) {
                    return Err(ParseError::Malformed);
                }
            } else {
                emit(&path, Event::Text(decode(value)?))?;
            }
            rest = tail;
        }
    }
    if !seen_root || !path.is_empty() {
        return Err(ParseError::Malformed);
    }
    Ok(())
}
