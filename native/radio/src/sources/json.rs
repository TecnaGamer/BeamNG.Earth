//! Bound the JSON tree before serde_json allocates it. The scan counts encoded
//! string bytes, commas and containers even in fields the source does not use.
//! serde_json then validates the full grammar at a known small maximum depth.
use super::*;
use serde_json::Value;

pub(super) fn document(input: &[u8], cap: usize) -> Result<Value> {
    let mut containers = Vec::new();
    let mut string_bytes = None;
    let mut escaped = false;
    let mut nodes = 0;
    for &b in bounded(input, cap)? {
        if let Some(n) = &mut string_bytes {
            if !escaped && b == b'"' {
                string_bytes = None;
            } else {
                *n += 1;
                if *n > MAX_FIELD_BYTES {
                    return Err(ParseError::Limit);
                }
                escaped = !escaped && b == b'\\';
            }
            continue;
        }
        match b {
            b'"' => string_bytes = Some(0),
            b'[' | b'{' => {
                if containers.len() >= 24 {
                    return Err(ParseError::Limit);
                }
                let max = if b == b'[' { MAX_ROWS } else { MAX_FIELDS };
                containers.push((b, max));
                nodes += 1;
            }
            b']' | b'}' => {
                let (open, _) = containers.pop().ok_or(ParseError::Malformed)?;
                if (open == b'[') != (b == b']') {
                    return Err(ParseError::Malformed);
                }
            }
            b',' => {
                let (_, left) = containers.last_mut().ok_or(ParseError::Malformed)?;
                *left -= 1;
                if *left == 0 {
                    return Err(ParseError::Limit);
                }
                nodes += 1;
            }
            _ => {}
        }
        if nodes > 300_000 {
            return Err(ParseError::Limit);
        }
    }
    serde_json::from_slice(input).map_err(|_| ParseError::Malformed)
}

pub(super) fn rows<'a>(doc: &'a Value, path: &str, max: usize) -> Result<&'a [Value]> {
    let rows = doc
        .pointer(path)
        .and_then(Value::as_array)
        .ok_or(ParseError::Malformed)?;
    if rows.len() > max {
        return Err(ParseError::Limit);
    }
    Ok(rows)
}

pub(super) fn string<'a>(v: &'a Value, field: &str) -> &'a str {
    v.get(field).and_then(Value::as_str).unwrap_or_default()
}

pub(super) fn name(v: &Value, field: &str) -> String {
    clean(string(v, field), NAME_CAP)
}

pub(super) fn number(v: &Value) -> Option<f64> {
    v.as_f64()
        .or_else(|| v.as_str()?.trim().parse().ok())
        .filter(|v| v.is_finite())
}
