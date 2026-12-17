//! The shared decision archives' digests (server/decisions.py, tq567): canonical JSON, a cell's slice of the weekly
//! shards, the ring digest and the ring itself, with the bytes the Python made (json.dumps(sort_keys=True,
//! separators=(",", ":"), ensure_ascii=True, allow_nan=False); the shard slice's node pad, index and order).
//! Pure Rust over `Val` (decslice.rs turns Python values into it); no PyO3 here, so it builds alone for parity checks.
//!
//! Inputs are JSON-decoded data. Narrowed from json.dumps (documented, never reached by such data): a dict key that is
//! not a str raises TypeError (Python wrote int / float / bool / None keys as text), nesting past MAX_DEPTH raises
//! RecursionError (Python's limit depends on its stack), a node that is not a list or tuple raises TypeError.
use std::collections::HashMap;

use sha2::{Digest, Sha256};

use crate::host::pyjson::push_f64;

pub const MAX_DEPTH: usize = 900;
pub const PAD: f64 = 0.002; // the joins' pad round a cell (decisions._shard_slice, railtags.PAD)
pub const INDEX_PAD: f64 = 0.003; // the node index's (a candidate test, wider than PAD)

/// A str as Python holds it: its text, or (lone surrogates) its code points.
#[derive(Clone, Debug, PartialEq)]
pub enum PStr {
    U(String),
    Cp(Vec<u32>),
}

impl PStr {
    pub fn cps(&self) -> Vec<u32> {
        match self {
            PStr::U(s) => s.chars().map(|c| c as u32).collect(),
            PStr::Cp(v) => v.clone(),
        }
    }

    pub fn is(&self, s: &str) -> bool {
        matches!(self, PStr::U(t) if t == s)
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum Val {
    Null,
    Bool(bool),
    Int(i64),
    /// an int past i64: int.__repr__'s text
    Big(String),
    Float(f64),
    Str(PStr),
    List(Vec<Val>),
    Dict(Vec<(PStr, Val)>),
    /// a dict with a key that is not a str (its type's name): TypeError when encoded
    BadKey(String),
    /// a value json.dumps cannot write (its type's name): TypeError when encoded
    Unsupported(String),
}

#[derive(Debug, PartialEq)]
pub enum E {
    Type(String),
    Value(String),
    Index(String),
    Overflow(String),
    Recursion(String),
}

pub fn type_name(v: &Val) -> &str {
    match v {
        Val::Null => "NoneType",
        Val::Bool(_) => "bool",
        Val::Int(_) | Val::Big(_) => "int",
        Val::Float(_) => "float",
        Val::Str(_) => "str",
        Val::List(_) => "list",
        Val::Dict(_) | Val::BadKey(_) => "dict",
        Val::Unsupported(t) => t,
    }
}

// --- canonical JSON ---------------------------------------------------------------------------------------------

fn push_str_ascii(out: &mut Vec<u8>, s: &PStr) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let u = |out: &mut Vec<u8>, c: u32| {
        out.extend_from_slice(b"\\u");
        for sh in [12, 8, 4, 0] {
            out.push(HEX[((c >> sh) & 15) as usize]);
        }
    };
    out.push(b'"');
    for c in s.cps() {
        match c {
            0x22 => out.extend_from_slice(b"\\\""),
            0x5c => out.extend_from_slice(b"\\\\"),
            0x0a => out.extend_from_slice(b"\\n"),
            0x0d => out.extend_from_slice(b"\\r"),
            0x09 => out.extend_from_slice(b"\\t"),
            0x08 => out.extend_from_slice(b"\\b"),
            0x0c => out.extend_from_slice(b"\\f"),
            0x20..=0x7e => out.push(c as u8),
            0x10000.. => {
                let v = c - 0x10000;
                u(out, 0xd800 | ((v >> 10) & 0x3ff));
                u(out, 0xdc00 | (v & 0x3ff));
            }
            _ => u(out, c),
        }
    }
    out.push(b'"');
}

/// json.dumps(v, sort_keys=True, ensure_ascii=True) with separators (",", ":") (compact) or (", ", ": "), and
/// allow_nan; errors in the order Python's encoder meets them (sorted keys).
pub fn encode(v: &Val, out: &mut Vec<u8>, compact: bool, allow_nan: bool, depth: usize) -> Result<(), E> {
    if depth > MAX_DEPTH {
        return Err(E::Recursion("maximum recursion depth exceeded while encoding a JSON object".into()));
    }
    match v {
        Val::Null => out.extend_from_slice(b"null"),
        Val::Bool(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
        Val::Int(i) => out.extend_from_slice(i.to_string().as_bytes()),
        Val::Big(t) => out.extend_from_slice(t.as_bytes()),
        Val::Float(x) => {
            if !x.is_finite() {
                if !allow_nan {
                    return Err(E::Value(format!("Out of range float values are not JSON compliant: {}",
                                                if x.is_nan() { "nan".to_string() } else if *x > 0.0 { "inf".into() } else { "-inf".into() })));
                }
                out.extend_from_slice(if x.is_nan() { b"NaN" } else if *x > 0.0 { b"Infinity" } else { b"-Infinity" });
            } else {
                push_f64(out, *x);
            }
        }
        Val::Str(s) => push_str_ascii(out, s),
        Val::List(l) => {
            out.push(b'[');
            for (i, item) in l.iter().enumerate() {
                if i > 0 {
                    out.extend_from_slice(if compact { b"," } else { b", " });
                }
                encode(item, out, compact, allow_nan, depth + 1)?;
            }
            out.push(b']');
        }
        Val::Dict(d) => {
            let mut keyed: Vec<(Vec<u32>, &PStr, &Val)> = d.iter().map(|(k, v)| (k.cps(), k, v)).collect();
            keyed.sort_by(|a, b| a.0.cmp(&b.0));
            out.push(b'{');
            for (i, (_, k, item)) in keyed.iter().enumerate() {
                if i > 0 {
                    out.extend_from_slice(if compact { b"," } else { b", " });
                }
                push_str_ascii(out, k);
                out.extend_from_slice(if compact { b":" } else { b": " });
                encode(item, out, compact, allow_nan, depth + 1)?;
            }
            out.push(b'}');
        }
        Val::BadKey(t) => {
            return Err(E::Type(format!("keys must be str in the decision digests (JSON data only), not {t}")));
        }
        Val::Unsupported(t) => return Err(E::Type(format!("Object of type {t} is not JSON serializable"))),
    }
    Ok(())
}

/// decisions.canonical: the compact, sorted, ASCII, NaN-refusing text.
pub fn canonical(v: &Val) -> Result<Vec<u8>, E> {
    let mut out = Vec::new();
    encode(v, &mut out, true, false, 0)?;
    Ok(out)
}

pub fn sha_hex(b: &[u8], n: usize) -> String {
    let d = Sha256::digest(b);
    let mut s = String::with_capacity(64);
    for x in d.iter() {
        s.push_str(&format!("{x:02x}"));
    }
    s.truncate(n);
    s
}

// --- cells -------------------------------------------------------------------------------------------------------

/// mapcells._lat_of(y, n): math.degrees(dmath.atan(dmath.sinh(math.pi * (1.0 - 2.0 * y / n)))).
fn lat_of(y: i64, n: i64) -> f64 {
    libm::atan(libm::sinh(std::f64::consts::PI * (1.0 - 2.0 * y as f64 / n as f64))) * (180.0 / std::f64::consts::PI)
}

/// mapcells.CellKey(z, x, y).bounds(): (lon0, lat0, lon1, lat1).
pub fn bounds(z: i64, x: i64, y: i64) -> (f64, f64, f64, f64) {
    let n = 1i64 << z;
    (x as f64 / n as f64 * 360.0 - 180.0, lat_of(y + 1, n), (x + 1) as f64 / n as f64 * 360.0 - 180.0, lat_of(y, n))
}

/// decisions.ring(cell, r): the cells within r of cell, rows by rows, x wrapping, rows past the poles left out.
pub fn ring(z: i64, x: i64, y: i64, r: i64) -> Result<Vec<(i64, i64, i64)>, E> {
    if !(0..=62).contains(&z) {
        return Err(E::Value(format!("zoom {z} out of range")));
    }
    let n = 1i64 << z;
    let mut out = Vec::new();
    for dy in -r..=r {
        for dx in -r..=r {
            if 0 <= y + dy && y + dy < n {
                out.push((z, (x + dx).rem_euclid(n), y + dy));
            }
        }
    }
    Ok(out)
}

/// decisions.dep_digest: the first hex of sha256(canonical([["z/x/y", d] for (c, d) in sorted(slices)])).
pub fn dep_digest(mut slices: Vec<((i64, i64, i64), String)>, hex: usize) -> Result<String, E> {
    slices.sort();
    let doc = Val::List(slices.into_iter()
        .map(|((z, x, y), d)| Val::List(vec![Val::Str(PStr::U(format!("{z}/{x}/{y}"))), Val::Str(PStr::U(d))]))
        .collect());
    Ok(sha_hex(&canonical(&doc)?, hex))
}

// --- numbers as Python compares and converts them ---------------------------------------------------------------

const TWO53: f64 = 9007199254740992.0;

fn big_sign(t: &str) -> i32 {
    if t.starts_with('-') { -1 } else { 1 }
}

/// Python's `b <= v` for a float b (finite) and a JSON value v: Some(result) or a TypeError.
fn le(b: f64, v: &Val) -> Result<bool, E> {
    Ok(match v {
        Val::Float(x) => b <= *x,
        Val::Bool(t) => b <= if *t { 1.0 } else { 0.0 },
        Val::Int(i) => {
            if (*i as f64).abs() < TWO53 { b <= *i as f64 } else { *i > 0 }
        }
        Val::Big(t) => big_sign(t) > 0,
        _ => return Err(E::Type(format!("'<=' not supported between instances of 'float' and '{}'", type_name(v)))),
    })
}

/// Python's `v <= b`.
fn ge(b: f64, v: &Val) -> Result<bool, E> {
    Ok(match v {
        Val::Float(x) => *x <= b,
        Val::Bool(t) => (if *t { 1.0 } else { 0.0 }) <= b,
        Val::Int(i) => {
            if (*i as f64).abs() < TWO53 { (*i as f64) <= b } else { *i < 0 }
        }
        Val::Big(t) => big_sign(t) < 0,
        _ => return Err(E::Type(format!("'<=' not supported between instances of '{}' and 'float'", type_name(v)))),
    })
}

/// Python's float(s) for a str (whitespace stripped, underscores between digits, inf / nan words).
fn float_of_str(s: &PStr) -> Result<f64, E> {
    let bad = || E::Value("could not convert string to float".into());
    let t: String = match s {
        PStr::U(t) => t.trim().to_string(),
        PStr::Cp(_) => return Err(bad()),
    };
    let b: Vec<char> = t.chars().collect();
    for (i, c) in b.iter().enumerate() {
        if *c == '_' && !(i > 0 && i + 1 < b.len() && b[i - 1].is_ascii_digit() && b[i + 1].is_ascii_digit()) {
            return Err(bad());
        }
    }
    let t: String = b.into_iter().filter(|c| *c != '_').collect();
    if t.is_empty() || !t.is_ascii() {
        return Err(bad());
    }
    t.parse::<f64>().map_err(|_| bad())
}

/// Python's float(v); TypeError / ValueError are the index's "skip", OverflowError is not.
fn float_of(v: &Val) -> Result<f64, E> {
    match v {
        Val::Float(x) => Ok(*x),
        Val::Bool(t) => Ok(if *t { 1.0 } else { 0.0 }),
        Val::Int(i) => Ok(*i as f64),
        Val::Big(t) => match t.parse::<f64>() {
            Ok(x) if x.is_finite() => Ok(x),
            _ => Err(E::Overflow("int too large to convert to float".into())),
        },
        Val::Str(s) => float_of_str(s),
        _ => Err(E::Type(format!("float() argument must be a string or a real number, not '{}'", type_name(v)))),
    }
}

/// Python's int(x) for a float x (toward zero), then `% n` (floor modulo); None: not reduced (the y rows).
fn int_of(x: f64) -> Result<f64, E> {
    if x.is_nan() {
        return Err(E::Value("cannot convert float NaN to integer".into()));
    }
    if x.is_infinite() {
        return Err(E::Overflow("cannot convert float infinity to integer".into()));
    }
    Ok(x.trunc())
}

fn mod_n(t: f64, n: i64) -> i64 {
    // (t an integer-valued float; past 2^126 it is a multiple of every n = 2^z, z <= 62)
    if t.abs() < 8.5e37 {
        (t as i128).rem_euclid(n as i128) as i64
    } else {
        0
    }
}

fn py_min(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

fn py_max(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

// --- the node index (decisions._nodes_near) -------------------------------------------------------------------------

/// A shard's nodes by z-cell (z of the cell that first asked), each bucket in the nodes' order.
pub struct NodeIndex {
    pub buckets: HashMap<(i64, i64, i64), Vec<usize>>,
}

fn item(nd: &Val, i: usize) -> Result<&Val, E> {
    match nd {
        Val::List(l) => l.get(i).ok_or_else(|| E::Index("list index out of range".into())),
        _ => Err(E::Type(format!("a decision slice node must be a list, not '{}'", type_name(nd)))),
    }
}

impl NodeIndex {
    pub fn build(nodes: &[Val], z: i64) -> Result<NodeIndex, E> {
        if !(0..=62).contains(&z) {
            return Err(E::Value(format!("zoom {z} out of range")));
        }
        let n = 1i64 << z;
        let nf = n as f64;
        let mut buckets: HashMap<(i64, i64, i64), Vec<usize>> = HashMap::new();
        for (k, nd) in nodes.iter().enumerate() {
            let lo = match item(nd, 1).and_then(float_of) {
                Ok(v) => v,
                Err(E::Type(_) | E::Value(_) | E::Index(_)) => continue,
                Err(e) => return Err(e),
            };
            let la = match item(nd, 2).and_then(float_of) {
                Ok(v) => v,
                Err(E::Type(_) | E::Value(_) | E::Index(_)) => continue,
                Err(e) => return Err(e),
            };
            let mut xs: Vec<i64> = Vec::with_capacity(2);
            for d in [-INDEX_PAD, INDEX_PAD] {
                let x = mod_n(int_of((lo + d + 180.0) / 360.0 * nf)?, n);
                if !xs.contains(&x) {
                    xs.push(x);
                }
            }
            let mut ys: Vec<i64> = Vec::with_capacity(2);
            for d in [-INDEX_PAD, INDEX_PAD] {
                let r = py_max(-85.05, py_min(85.05, la + d)) * (std::f64::consts::PI / 180.0);
                let yv = (1.0 - libm::log(libm::tan(r) + 1.0 / libm::cos(r)) / std::f64::consts::PI) / 2.0 * nf;
                ys.push(int_of(yv)? as i64); // det-ok: an index (Python: the platform's tan / cos / log)
            }
            let (x0, x1) = (*xs.iter().min().unwrap(), *xs.iter().max().unwrap());
            let xr: Vec<i64> = if x1 - x0 <= 1 { (x0..=x1).collect() } else { xs.clone() };
            let (y0, y1) = (*ys.iter().min().unwrap(), *ys.iter().max().unwrap());
            for x in xr {
                for y in y0..=y1 {
                    buckets.entry((z, x, y)).or_default().push(k);
                }
            }
        }
        Ok(NodeIndex { buckets })
    }

    pub fn of(&self, cell: (i64, i64, i64)) -> &[usize] {
        self.buckets.get(&cell).map(|v| v.as_slice()).unwrap_or(&[])
    }
}

// --- a cell's slice ---------------------------------------------------------------------------------------------------

/// One weekly shard as a cell's join reads it (decisions._shard_slice's inputs, the lookups made by railtags).
pub struct ShardReads {
    pub ids: Vec<Val>,
    /// railtags._tags_of(ways, ids) (each a tags value or Null)
    pub found: Vec<Val>,
    /// Some([(column, [value or Null per id])]): the lane shard's road rules (Rules, ids non-empty)
    pub rules: Option<Vec<(PStr, Vec<Val>)>>,
    /// the candidate nodes (every node under INDEX_MIN, else the index bucket of the cell), in the shard's order
    pub nodes: Vec<Val>,
}

/// railtags.slice_tags: a way's tags without the lifecycle tags unless BNE_RAIL_LIFECYCLE is on.
fn slice_tags(t: &Val, lifecycle_on: bool, lifecycle: &[String]) -> Val {
    if let Val::Dict(d) = t {
        if !lifecycle_on && d.iter().any(|(k, _)| lifecycle.iter().any(|l| k.is(l))) {
            return Val::Dict(d.iter().filter(|(k, _)| !lifecycle.iter().any(|l| k.is(l))).cloned().collect());
        }
    }
    t.clone()
}

/// decisions._shard_slice: {"ways", "rules"?, "nodes"} of one shard for cell.
pub fn shard_slice(r: ShardReads, cell: (i64, i64, i64), lifecycle_on: bool, lifecycle: &[String]) -> Result<Val, E> {
    let pair = |i: &Val, v: Val| Val::List(vec![i.clone(), v]);
    let mut out: Vec<(PStr, Val)> = Vec::new();
    let ways = r.ids.iter().zip(r.found.iter()).filter(|(_, t)| !matches!(t, Val::Null))
        .map(|(i, t)| pair(i, slice_tags(t, lifecycle_on, lifecycle))).collect();
    out.push((PStr::U("ways".into()), Val::List(ways)));
    if let Some(rules) = r.rules {
        let mut by: Vec<(PStr, Val)> = Vec::new();
        for (c, vals) in rules {
            let l = r.ids.iter().zip(vals).filter(|(_, v)| !matches!(v, Val::Null)).map(|(i, v)| pair(i, v)).collect();
            by.retain(|(k, _)| *k != c);
            by.push((c, Val::List(l)));
        }
        out.push((PStr::U("rules".into()), Val::Dict(by)));
    }
    let (lon0, lat0, lon1, lat1) = bounds(cell.0, cell.1, cell.2);
    let mut kept: Vec<(Vec<u8>, Val)> = Vec::new();
    for nd in r.nodes {
        let inside = le(lon0 - PAD, item(&nd, 1)?)? && ge(lon1 + PAD, item(&nd, 1)?)?
            && le(lat0 - PAD, item(&nd, 2)?)? && ge(lat1 + PAD, item(&nd, 2)?)?;
        if inside {
            kept.push((Vec::new(), nd));
        }
    }
    for k in kept.iter_mut() {
        encode(&k.1, &mut k.0, false, true, 0)?; // (the sort key: json.dumps(nd, sort_keys=True))
    }
    kept.sort_by(|a, b| a.0.cmp(&b.0));
    out.push((PStr::U("nodes".into()), Val::List(kept.into_iter().map(|k| k.1).collect())));
    Ok(Val::Dict(out))
}

/// decisions.slice_digest's doc and digest (32 hex) from its parts in its order ("dedecks" the build's name,
/// "osmtags" the digest, "rails" / "lanes" their shard_slice; None: "off").
pub fn slice_digest(parts: Vec<(String, Option<Val>)>) -> Result<String, E> {
    let mut doc: Vec<(PStr, Val)> = Vec::new();
    for (name, v) in parts {
        let k = PStr::U(name);
        doc.retain(|(d, _)| *d != k);
        doc.push((k, v.unwrap_or_else(|| Val::Str(PStr::U("off".into())))));
    }
    Ok(sha_hex(&canonical(&Val::Dict(doc))?, 32))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(t: &str) -> Val {
        Val::Str(PStr::U(t.into()))
    }

    #[test]
    fn canonical_sorted_ascii() {
        let v = Val::Dict(vec![
            (PStr::U("b".into()), Val::List(vec![Val::Int(1), Val::Float(1e16), Val::Float(1e-5), Val::Float(-0.0)])),
            (PStr::U("a".into()), s("\u{e9}\u{7f}\n\"\\\u{1F600}")),
            (PStr::U("c".into()), Val::Dict(vec![])),
        ]);
        assert_eq!(String::from_utf8(canonical(&v).unwrap()).unwrap(),
                   "{\"a\":\"\\u00e9\\u007f\\n\\\"\\\\\\ud83d\\ude00\",\"b\":[1,1e+16,1e-05,-0.0],\"c\":{}}");
        assert!(matches!(canonical(&Val::Float(f64::NAN)), Err(E::Value(_))));
        assert!(matches!(canonical(&Val::BadKey("int".into())), Err(E::Type(_))));
        let mut o = Vec::new();
        encode(&Val::Dict(vec![(PStr::U("k".into()), Val::List(vec![Val::Int(1), Val::Float(f64::NAN)]))]), &mut o,
               false, true, 0).unwrap();
        assert_eq!(o, br#"{"k": [1, NaN]}"#);
    }

    #[test]
    fn ring_and_dep() {
        let r = ring(14, 16383, 0, 1).unwrap();
        assert_eq!(r, vec![(14, 16382, 0), (14, 16383, 0), (14, 0, 0), (14, 16382, 1), (14, 16383, 1), (14, 0, 1)]);
        // (server/tests/test_decslice.py's fixed vector)
        let ring = ring(14, 4706, 6245, 2).unwrap();
        let sl: Vec<_> = ring.iter().enumerate().map(|(i, c)| (*c, format!("{:032x}", i * 7919))).rev().collect();
        assert_eq!(dep_digest(sl, 16).unwrap(), "f27d04f7314a54e8");
    }

    #[test]
    fn index_errors_as_python() {
        let nodes: Vec<Val> = vec![Val::List(vec![Val::Int(1), Val::Float(f64::INFINITY), Val::Float(1.0)])];
        assert!(matches!(NodeIndex::build(&nodes, 14), Err(E::Overflow(_))));
        let nodes: Vec<Val> = vec![Val::List(vec![Val::Int(1)]), Val::List(vec![Val::Int(1), s("x"), Val::Float(1.0)])];
        assert!(NodeIndex::build(&nodes, 14).unwrap().buckets.is_empty());
    }
}
