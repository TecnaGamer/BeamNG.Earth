//! compiler/web/manifest.py profile. The ledger has a different JSON dialect.
use crate::{Error::Integrity, Result};
use o3e_reader::{digest::sha256, value::Value};
use std::fmt::Write;

pub fn digest(index: &Value) -> Result<[u8; 32]> {
    let mut out = String::new();
    encode(index, true, &mut out)?;
    Ok(sha256(out.as_bytes()))
}

fn quote(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            c if c < ' ' => write!(out, "\\u{:04x}", c as u32).expect("string write"),
            _ => out.push(c),
        }
    }
    out.push('"');
}

// Rust's shortest formatter rounds exact decimal ties up. Reprint at
// that precision with ties-to-even, retaining a round-trip check for
// powers of two where the rounding interval can be asymmetric.
fn number(n: f64) -> Result<String> {
    if !n.is_finite() || n.abs() >= 9007199254740992.0 {
        return Err(Integrity("number"));
    }
    if n.fract() == 0.0 {
        return Ok((n as i64).to_string());
    }
    let scientific = n.abs() < 1e-6;
    let shortest = if scientific {
        format!("{n:e}")
    } else {
        n.to_string()
    };
    let mantissa = shortest.split('e').next().ok_or(Integrity("number"))?;
    let places = mantissa.split_once('.').map_or(0, |(_, tail)| tail.len());
    let even = if scientific {
        format!("{n:.places$e}")
    } else {
        format!("{n:.places$}")
    };
    Ok(if even.parse() == Ok(n) {
        even
    } else {
        shortest
    })
}

fn encode(value: &Value, top: bool, out: &mut String) -> Result<()> {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Num(n) => out.push_str(&number(*n)?),
        Value::Str(s) => quote(s, out),
        Value::List(values) => {
            out.push('[');
            for (i, v) in values.iter().enumerate() {
                if i != 0 {
                    out.push(',');
                }
                encode(v, false, out)?;
            }
            out.push(']');
        }
        Value::Dict(fields) => {
            let mut pairs: Vec<_> = fields
                .iter()
                .filter(|(k, _)| !top || &**k != "build")
                .collect();
            pairs.sort_unstable_by(|a, b| a.0.encode_utf16().cmp(b.0.encode_utf16()));
            out.push('{');
            for (i, (key, v)) in pairs.into_iter().enumerate() {
                if i != 0 {
                    out.push(',');
                }
                quote(key, out);
                out.push(':');
                encode(v, false, out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use o3e_reader::tables::parse_manifest;

    #[test]
    fn shared_manifest_vectors() {
        let vectors = parse_manifest(include_bytes!(
            "../../../compiler/tests/manifest_vectors.json"
        ))
        .unwrap();
        for case in vectors.field("valid").unwrap().list().unwrap() {
            let field = |name| case.field(name).unwrap().str().unwrap();
            let index = parse_manifest(field("input").as_bytes()).unwrap();
            let mut out = String::new();
            encode(&index, true, &mut out).unwrap();
            assert_eq!(out, field("canonical"));
            let sha = crate::hex(&digest(&index).unwrap());
            assert_eq!(sha, field("manifest_sha256"));
            assert_eq!(&sha[..16], field("build"));
        }
        for case in vectors.field("invalid").unwrap().list().unwrap() {
            let input = case.str().unwrap();
            if let Ok(index) = parse_manifest(input.as_bytes()) {
                assert!(digest(&index).is_err(), "accepted {input}");
            }
        }
    }

    #[test]
    fn canonical_profile() {
        let v = parse_manifest(br#"{"build":"x","\ue000":1e-6,"\ud800\udc00":{"build":-0.0},"a":["\u000b\b\n\/",1.25e-7,5e-324,1424953923781206.25]}"#).unwrap();
        let mut out = String::new();
        encode(&v, true, &mut out).unwrap();
        assert_eq!(
            out,
            r#"{"a":["\u000b\b\n/",1.25e-7,5e-324,1424953923781206.2],"𐀀":{"build":0},"":0.000001}"#
        );
        assert!(number(9007199254740992.0).is_err());
        for s in [r#"{"a":0,"\u0061":2}"#, r#""\udfff""#, "1e999", "{}[]"] {
            assert!(parse_manifest(s.as_bytes()).is_err());
        }
    }
}
