//! The shared decision archives' digests (server/decisions.py, tq567): canonical JSON, a cell's slice of the weekly
//! shards, the ring digest and the ring itself, with the bytes the Python made (json.dumps(sort_keys=True,
//! separators=(",", ":"), ensure_ascii=True, allow_nan=False); the shard slice's node pad, index and order).
//! Pure Rust over `Val` (decslice.rs turns Python values into it); no PyO3 here, so it builds alone for parity checks.
//! Slice rule 2 (tq557): a cell's `w/` ways record (write / strict parse), the joinfree slice (a cell without ways:
//! its rails / lanes parts "noways" or "off") and the archive's three-way merge rule (tools/build_decisions assemble).
//!
//! Inputs are JSON-decoded data. Narrowed from json.dumps (documented): a dict key that is not a str raises TypeError
//! (Python wrote int / float / bool / None keys as text; never in JSON data), nesting past MAX_DEPTH raises
//! RecursionError (Python 3.14's limit is its C stack's, tens of thousands deep: malformed JSON deeper than 900 can
//! reach it; the shards' schema is 3 deep). Such errors are values (`Val::BadKey`, `Val::Raise`) raised where the
//! encoder meets them, so they come in Python's order (sorted keys) and never from data the Python did not read.
//! The node filter and the node index's coordinates are read by decslice.rs through Python itself (nd[1], nd[2],
//! float(), `<=`): their errors are Python's own.
use std::collections::{BTreeMap, BTreeSet, HashMap};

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
    /// an error the encoder raises when it gets here (nesting past MAX_DEPTH, an int too long for int.__repr__)
    Raise(E),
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

#[derive(Clone, Debug, PartialEq)]
pub enum E {
    Type(String),
    Value(String),
    Index(String),
    Overflow(String),
    Recursion(String),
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
        Val::Raise(e) => return Err(e.clone()),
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

// --- numbers as Python converts them ----------------------------------------------------------------------------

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
    z: i64,
    pub buckets: HashMap<(i64, i64, i64), Vec<usize>>,
}

impl NodeIndex {
    /// An empty index at zoom z (the asking cell's).
    pub fn new(z: i64) -> Result<NodeIndex, E> {
        if !(0..=62).contains(&z) {
            return Err(E::Value(format!("zoom {z} out of range")));
        }
        Ok(NodeIndex { z, buckets: HashMap::new() })
    }

    /// Node k at (lo, la) = (float(nd[1]), float(nd[2])) (the caller skips a node whose coordinates Python could
    /// not read: TypeError / ValueError / IndexError); int(nan) raises ValueError, int(inf) OverflowError, as the
    /// Python's did outside its try.
    pub fn add(&mut self, k: usize, lo: f64, la: f64) -> Result<(), E> {
        let (z, n) = (self.z, 1i64 << self.z);
        let nf = n as f64;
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
                self.buckets.entry((z, x, y)).or_default().push(k);
            }
        }
        Ok(())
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
    /// the kept nodes: list(nd) of each candidate (every node under 64, else the index bucket of the cell) inside
    /// pad_bounds (decslice.rs tests that with Python's own nd[1] / nd[2] / `<=`), in the shard's order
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

/// The node filter's bounds of cell: (lon0 - PAD, lon1 + PAD, lat0 - PAD, lat1 + PAD) (decisions._shard_slice's
/// `lon0 - pad <= nd[1] <= lon1 + pad and lat0 - pad <= nd[2] <= lat1 + pad`).
pub fn pad_bounds(cell: (i64, i64, i64)) -> (f64, f64, f64, f64) {
    let (lon0, lat0, lon1, lat1) = bounds(cell.0, cell.1, cell.2);
    (lon0 - PAD, lon1 + PAD, lat0 - PAD, lat1 + PAD)
}

/// decisions._shard_slice: {"ways", "rules"?, "nodes"} of one shard (the nodes already filtered: pad_bounds).
pub fn shard_slice(r: ShardReads, lifecycle_on: bool, lifecycle: &[String]) -> Result<Val, E> {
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
    let mut kept: Vec<(Vec<u8>, Val)> = r.nodes.into_iter().map(|nd| (Vec::new(), nd)).collect();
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

// --- tq557: slice rule 2 (the ways record, the joinfree slice, the three-way merge; PLAN-v6 §4.1, §5.1) -----------

/// The slice rule the vkey doc names (decisions.vkey_doc "slice_rule"): 2 = the joinfree slice and the ways record.
pub const DEC_SLICE_RULE: i64 = 2;

/// A trusted cell with no ways and no rail / road rows: exactly these bytes.
pub const WAYS_MARKER: &[u8] = b"{\"noways\":true}";

/// A cell's `w/` record: None when the cell's read is not trusted; its ids (the caller's order) as
/// json.dumps(ids, separators=(",", ":")) writes them (build_decisions.py's form); no ids: WAYS_MARKER when both
/// row counts are 0, else `[]`.
pub fn ways_record(trusted: bool, ids: &[PStr], rail_rows: u64, road_rows: u64) -> Option<Vec<u8>> {
    if !trusted {
        return None;
    }
    if ids.is_empty() {
        return Some(if rail_rows == 0 && road_rows == 0 { WAYS_MARKER.to_vec() } else { b"[]".to_vec() });
    }
    let mut out = vec![b'['];
    for (i, s) in ids.iter().enumerate() {
        if i > 0 {
            out.push(b',');
        }
        push_str_ascii(&mut out, s);
    }
    out.push(b']');
    Some(out)
}

fn pstr_of(cps: Vec<u32>) -> PStr {
    // (surrogate pairs joined as json.loads joins them; a lone one stays a code point)
    let mut out: Vec<u32> = Vec::with_capacity(cps.len());
    let mut i = 0;
    while i < cps.len() {
        let c = cps[i];
        if (0xd800..0xdc00).contains(&c) && i + 1 < cps.len() && (0xdc00..0xe000).contains(&cps[i + 1]) {
            out.push(0x10000 + ((c - 0xd800) << 10) + (cps[i + 1] - 0xdc00));
            i += 2;
        } else {
            out.push(c);
            i += 1;
        }
    }
    match out.iter().map(|&c| char::from_u32(c)).collect::<Option<String>>() {
        Some(s) => PStr::U(s),
        None => PStr::Cp(out),
    }
}

/// A `w/` record's (ids, marker): exactly WAYS_MARKER, or a JSON array of strings in the very bytes ways_record
/// writes for them (no spaces, ASCII, its escapes); anything else ValueError.
pub fn ways_parse(b: &[u8]) -> Result<(Vec<PStr>, bool), E> {
    if b == WAYS_MARKER {
        return Ok((vec![], true));
    }
    let bad = || E::Value(format!("not a ways record: {:?}", String::from_utf8_lossy(&b[..b.len().min(64)])));
    if b.first() != Some(&b'[') {
        return Err(bad());
    }
    let mut i = 1;
    let mut ids = Vec::new();
    if b.get(i) == Some(&b']') {
        i += 1;
    } else {
        loop {
            if b.get(i) != Some(&b'"') {
                return Err(bad());
            }
            i += 1;
            let mut cps: Vec<u32> = Vec::new();
            loop {
                let c = *b.get(i).ok_or_else(bad)?;
                i += 1;
                match c {
                    b'"' => break,
                    b'\\' => {
                        let e = *b.get(i).ok_or_else(bad)?;
                        i += 1;
                        cps.push(match e {
                            b'"' => 0x22,
                            b'\\' => 0x5c,
                            b'n' => 0x0a,
                            b'r' => 0x0d,
                            b't' => 0x09,
                            b'b' => 0x08,
                            b'f' => 0x0c,
                            b'u' => {
                                let h = b.get(i..i + 4).ok_or_else(bad)?;
                                if !h.iter().all(|x| x.is_ascii_hexdigit()) {
                                    return Err(bad());
                                }
                                i += 4;
                                u32::from_str_radix(std::str::from_utf8(h).map_err(|_| bad())?, 16).map_err(|_| bad())?
                            }
                            _ => return Err(bad()),
                        });
                    }
                    0x20..=0x7e => cps.push(c as u32),
                    _ => return Err(bad()),
                }
            }
            ids.push(pstr_of(cps));
            match b.get(i) {
                Some(b',') => i += 1,
                Some(b']') => {
                    i += 1;
                    break;
                }
                _ => return Err(bad()),
            }
        }
    }
    if i != b.len() {
        return Err(bad());
    }
    // (strict: only the bytes the record's writer makes, so one list has one record)
    if ways_record(true, &ids, 1, 0).as_deref() != Some(b) {
        return Err(bad());
    }
    Ok((ids, false))
}

/// One part of a slice doc as the caller gave it: None ("off"), True (rails / lanes on, no ways: "noways", in a
/// joinfree slice only), a shard slice (DecSlice), or any other value.
#[derive(Clone, Debug, PartialEq)]
pub enum Part {
    Off,
    NoWays,
    Slice(Val),
    Val(Val),
}

/// slice_digest of parts. joinfree (rule 2's cell without ways): a "rails" / "lanes" part is NoWays ("noways") or
/// Off ("off"); a shard slice or any other value there is ValueError. Not joinfree: NoWays in "rails" / "lanes" is
/// ValueError; the rest has the bytes slice_digest had (NoWays elsewhere: the value true).
pub fn slice_parts(parts: Vec<(String, Part)>, joinfree: bool) -> Result<String, E> {
    let mut ps = Vec::with_capacity(parts.len());
    for (name, p) in parts {
        let shard = name == "rails" || name == "lanes";
        let v = match p {
            Part::Off => None,
            Part::NoWays if shard && joinfree => Some(Val::Str(PStr::U("noways".into()))),
            Part::NoWays if shard => {
                return Err(E::Value(format!("slice part {name}: True (source on, no ways) only in a joinfree slice")));
            }
            Part::NoWays => Some(Val::Bool(true)),
            Part::Slice(_) | Part::Val(_) if shard && joinfree => {
                return Err(E::Value(format!("a joinfree slice's {name} part is True or None, not a shard slice")));
            }
            Part::Slice(v) | Part::Val(v) => Some(v),
        };
        ps.push((name, v));
    }
    slice_digest(ps)
}

/// dec_merge's answer (each sorted): the job's full keys taken (items and the `w/` records that change), the
/// parent's kept (items and `w/`), the job items superseded (P's item stays), the parent items retired (their ring
/// holds a `w/` that changes; a retired item may also be replaced by a taken one of its base key).
#[derive(Debug, PartialEq)]
pub struct Merge {
    pub take_job: Vec<String>,
    pub keep_parent: Vec<String>,
    pub superseded: Vec<String>,
    pub retired: Vec<String>,
}

enum Key {
    Ways,
    Item { base: String, ring: Vec<String> },
}

fn cell_num(t: &str) -> Option<i64> {
    // (decimal as int() writes it: digits, no sign, no leading zero)
    if t.is_empty() || !t.bytes().all(|c| c.is_ascii_digit()) || (t.len() > 1 && t.starts_with('0')) {
        return None;
    }
    t.parse().ok()
}

fn cell3(z: &str, x: &str, y: &str) -> Option<(i64, i64, i64)> {
    let (z, x, y) = (cell_num(z)?, cell_num(x)?, cell_num(y)?);
    if z > 62 || x >= 1i64 << z || y >= 1i64 << z {
        return None;
    }
    Some((z, x, y))
}

fn ways_key((z, x, y): (i64, i64, i64)) -> String {
    format!("w/{z}_{x}_{y}")
}

/// A full key: `w/<z>_<x>_<y>`, `p/<sig>/<z>_<x>_<y>@<dep>` (ring rp) or `f/<layer>/<kind>/<extra>/<z>/<x>/<y>@<dep>`
/// (ring rf); the base key is the text before the first `@` (decisions.base_key).
fn classify(k: &str, rp: i64, rf: i64) -> Result<Key, E> {
    let bad = || E::Value(format!("not a decision key: {k:?}"));
    if let Some(rest) = k.strip_prefix("w/") {
        let f: Vec<&str> = rest.split('_').collect();
        if f.len() != 3 || cell3(f[0], f[1], f[2]).is_none() {
            return Err(bad());
        }
        return Ok(Key::Ways);
    }
    let (base, dep) = k.split_once('@').ok_or_else(bad)?;
    if dep.is_empty() {
        return Err(bad());
    }
    let (cell, r) = if base.starts_with("p/") {
        let segs: Vec<&str> = base.split('/').collect();
        let f: Vec<&str> = segs[segs.len() - 1].split('_').collect();
        if segs.len() < 3 || f.len() != 3 {
            return Err(bad());
        }
        (cell3(f[0], f[1], f[2]).ok_or_else(bad)?, rp)
    } else if base.starts_with("f/") {
        let segs: Vec<&str> = base.rsplitn(4, '/').collect();
        if segs.len() != 4 || !segs[3].starts_with("f/") {
            return Err(bad());
        }
        (cell3(segs[2], segs[1], segs[0]).ok_or_else(bad)?, rf)
    } else {
        return Err(bad());
    };
    let ring = ring(cell.0, cell.1, cell.2, r)?.into_iter().map(ways_key).collect();
    Ok(Key::Item { base: base.to_string(), ring })
}

/// The three-way merge of one block (PLAN-v6 §5.1): base (B, the run's base), parent (P, the remote now) and job (J,
/// the run's jobs, already agreed), each full key -> payload sha256.
/// - P-changed: P's items (p/, f/) that B lacks or holds with other bytes.
/// - J has a cell's `w/` with bytes other than P's: a conflict (P's `w/` stays) when (a) P's differs from B's, or
///   (b) it lies in the ring of a P-changed item.
/// - A job item is taken iff its ring holds no conflict cell and P's keys (and bytes) of its base key equal B's;
///   else superseded.
/// - A cell's `w/` changes (J's taken) when J's differs from P's, it is no conflict and it lies in the ring of a taken
///   item; otherwise P's stays (a `w/` no surviving item reads retires nothing).
/// - A parent item is retired when it is not P-changed and its ring holds a changing cell; else dropped when a taken
///   item has its base key; else kept. A `w/` of P is kept unless J's changes it (then J's is taken).
pub fn merge(base: &BTreeMap<String, String>, parent: &BTreeMap<String, String>, job: &BTreeMap<String, String>,
             ring_plans: i64, ring_facts: i64) -> Result<Merge, E> {
    if ring_plans < 0 || ring_facts < 0 {
        return Err(E::Value(format!("rings must be >= 0: {ring_plans}, {ring_facts}")));
    }
    let mut keys: BTreeMap<&str, Key> = BTreeMap::new();
    for m in [base, parent, job] {
        for k in m.keys() {
            if !keys.contains_key(k.as_str()) {
                keys.insert(k, classify(k, ring_plans, ring_facts)?);
            }
        }
    }
    let item = |k: &str| match &keys[k] {
        Key::Item { base, ring } => Some((base.as_str(), ring)),
        Key::Ways => None,
    };
    let by_base = |m: &'_ BTreeMap<String, String>| {
        let mut out: BTreeMap<String, BTreeMap<String, String>> = BTreeMap::new();
        for (k, v) in m {
            if let Some((b, _)) = item(k) {
                out.entry(b.to_string()).or_default().insert(k.clone(), v.clone());
            }
        }
        out
    };
    let (b_by, p_by) = (by_base(base), by_base(parent));
    let p_changed: BTreeSet<&str> = parent.iter()
        .filter(|(k, v)| item(k).is_some() && base.get(*k) != Some(*v)).map(|(k, _)| k.as_str()).collect();
    let pc_ring: BTreeSet<&str> = p_changed.iter().flat_map(|k| item(k).unwrap().1.iter().map(|c| c.as_str())).collect();
    let (mut conflict, mut changes): (BTreeSet<&str>, BTreeSet<&str>) = (BTreeSet::new(), BTreeSet::new());
    for (k, jv) in job.iter().filter(|(k, _)| item(k).is_none()) {
        let (pv, bv) = (parent.get(k), base.get(k));
        let differs = pv != Some(jv);
        if (pv != bv && differs) || (differs && pc_ring.contains(k.as_str())) {
            conflict.insert(k);
        } else if differs {
            changes.insert(k);
        }
    }
    let mut m = Merge { take_job: vec![], keep_parent: vec![], superseded: vec![], retired: vec![] };
    let mut taken: BTreeSet<&str> = BTreeSet::new();
    let mut taken_ring: BTreeSet<&str> = BTreeSet::new();
    for k in job.keys() {
        if let Some((b, ring)) = item(k) {
            if !ring.iter().any(|c| conflict.contains(c.as_str())) && p_by.get(b) == b_by.get(b) {
                taken.insert(b);
                taken_ring.extend(ring.iter().map(|c| c.as_str()));
                m.take_job.push(k.clone());
            } else {
                m.superseded.push(k.clone());
            }
        }
    }
    // (only a `w/` a taken item reads changes: one no surviving item needs keeps P's, and retires nothing; Codex tq557
    // r1 P2-D, a wholly superseded job retired an unchanged parent fact with no `lost` verdict)
    let changed: BTreeSet<&str> = changes.intersection(&taken_ring).copied().collect();
    m.take_job.extend(changed.iter().map(|k| k.to_string()));
    for k in parent.keys() {
        match item(k) {
            Some((b, ring)) => {
                if !p_changed.contains(k.as_str()) && ring.iter().any(|c| changed.contains(c.as_str())) {
                    m.retired.push(k.clone());
                } else if !taken.contains(b) {
                    m.keep_parent.push(k.clone());
                }
            }
            None if !changed.contains(k.as_str()) => m.keep_parent.push(k.clone()),
            None => {}
        }
    }
    for v in [&mut m.take_job, &mut m.keep_parent, &mut m.superseded, &mut m.retired] {
        v.sort();
    }
    Ok(m)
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
        let mut ix = NodeIndex::new(14).unwrap();
        assert!(matches!(ix.add(0, f64::INFINITY, 1.0), Err(E::Overflow(_))));
        assert!(matches!(ix.add(0, f64::NAN, 1.0), Err(E::Value(_))));
        assert!(ix.buckets.is_empty());
        ix.add(3, 0.0, 0.0).unwrap();
        assert_eq!(ix.of((14, 8192, 8192)), &[3]);
        assert!(matches!(canonical(&Val::List(vec![Val::Float(f64::NAN), Val::Raise(E::Recursion("r".into()))])),
                         Err(E::Value(_))));
    }

    // --- tq557: the ways record, the joinfree slice, the three-way merge (PLAN-v6 §4.1, §5.1) ------------------

    fn ids(v: &[&str]) -> Vec<PStr> {
        v.iter().map(|t| PStr::U(t.to_string())).collect()
    }

    #[test]
    fn ways_record_untrusted_none() {
        assert_eq!(ways_record(false, &ids(&["1"]), 1, 1), None);
        assert_eq!(ways_record(false, &[], 0, 0), None);
    }

    #[test]
    fn ways_record_ids_list_bytes_equal_json_dumps() {
        // (python3: json.dumps(["1", "22", "\u00e9"], separators=(",", ":")), build_decisions.py:379)
        assert_eq!(ways_record(true, &ids(&["1", "22", "\u{e9}"]), 0, 0).unwrap(), br#"["1","22","\u00e9"]"#.to_vec());
        assert_eq!(ways_record(true, &ids(&["987654321"]), 4, 2).unwrap(), br#"["987654321"]"#.to_vec());
        // (the order as given: the caller's sorted ids)
        assert_eq!(ways_record(true, &ids(&["2", "10"]), 0, 0).unwrap(), br#"["2","10"]"#.to_vec());
    }

    #[test]
    fn ways_record_marker() {
        assert_eq!(ways_record(true, &[], 0, 0).unwrap(), br#"{"noways":true}"#.to_vec());
        assert_eq!(WAYS_MARKER, br#"{"noways":true}"#);
    }

    #[test]
    fn ways_record_rows_without_ids_list() {
        assert_eq!(ways_record(true, &[], 3, 0).unwrap(), b"[]".to_vec());
        assert_eq!(ways_record(true, &[], 0, 1).unwrap(), b"[]".to_vec());
    }

    #[test]
    fn ways_parse_strict() {
        assert_eq!(ways_parse(br#"{"noways":true}"#).unwrap(), (vec![], true));
        assert_eq!(ways_parse(b"[]").unwrap(), (vec![], false));
        assert_eq!(ways_parse(br#"["1","22"]"#).unwrap(), (ids(&["1", "22"]), false));
        assert_eq!(ways_parse(br#"["\u00e9","a\"b\\"]"#).unwrap(), (ids(&["\u{e9}", "a\"b\\"]), false));
        assert_eq!(ways_parse(br#"["\ud83d\ude00"]"#).unwrap(), (ids(&["\u{1F600}"]), false));
        assert_eq!(ways_parse(br#"["\ud800"]"#).unwrap(), (vec![PStr::Cp(vec![0xd800])], false));
        for bad in [&br#"{"noways": true}"#[..], br#"{"noways":false}"#, br#"{"noways":true} "#, br#"{}"#, b"",
                    b" []", b"[]\n", b"[ ]", br#"["1", "2"]"#, br#"["1",]"#, br#"[1]"#, br#"["1",2]"#, br#"[null]"#,
                    br#"["1"]x"#, br#"["1""#, br#""1""#, br#"["\u0031"]"#, br#"["\x"]"#, br#"["\u00E9"]"#,
                    br#"["\/"]"#, "[\"\u{e9}\"]".as_bytes(), b"[\"a\tb\"]", br#"[["1"]]"#, br#"["\ud83d"#] {
            assert!(matches!(ways_parse(bad), Err(E::Value(_))), "{:?}", String::from_utf8_lossy(bad));
        }
        // (a record parses back to its ids, every form)
        for v in [vec![], vec!["1"], vec!["3", "\u{e9}", "x\ny"]] {
            for rows in [0, 5] {
                let r = ways_record(true, &ids(&v), rows, 0).unwrap();
                let (got, marker) = ways_parse(&r).unwrap();
                assert_eq!(got, ids(&v));
                assert_eq!(marker, v.is_empty() && rows == 0);
            }
        }
    }

    const OSM: &str = "0123456789abcdef0123456789abcdef";

    fn parts(rails: Part, lanes: Part) -> Vec<(String, Part)> {
        vec![("osmtags".into(), Part::Val(s(OSM))), ("rails".into(), rails), ("lanes".into(), lanes)]
    }

    #[test]
    fn slice_joinfree_on_vs_off_differ() {
        let on = slice_parts(parts(Part::NoWays, Part::Off), true).unwrap();
        let off = slice_parts(parts(Part::Off, Part::Off), true).unwrap();
        assert_ne!(on, off);
        // (python3 hashlib over json.dumps(doc, sort_keys=True, separators=(",", ":"))[:32])
        assert_eq!(on, "28c8fc570f58f9ad9a32f027c3c2fb57");
        assert_eq!(off, "a1e14869c61cce5b3359274360268b58");
        assert_eq!(slice_parts(parts(Part::NoWays, Part::NoWays), true).unwrap(), "f9331daa9908445064b39c1a1ec3d932");
    }

    #[test]
    fn slice_joinfree_rejects_decslice() {
        let sl = || Part::Slice(Val::Dict(vec![(PStr::U("ways".into()), Val::List(vec![]))]));
        assert!(matches!(slice_parts(parts(sl(), Part::Off), true), Err(E::Value(_))));
        assert!(matches!(slice_parts(parts(Part::Off, sl()), true), Err(E::Value(_))));
        // (any other value in a joinfree rails / lanes part)
        assert!(matches!(slice_parts(parts(Part::Val(s("noways")), Part::Off), true), Err(E::Value(_))));
        assert!(matches!(slice_parts(parts(Part::Val(Val::Bool(false)), Part::Off), true), Err(E::Value(_))));
        // (True without joinfree)
        assert!(matches!(slice_parts(parts(Part::NoWays, Part::Off), false), Err(E::Value(_))));
        assert!(matches!(slice_parts(parts(Part::Off, Part::NoWays), false), Err(E::Value(_))));
    }

    #[test]
    fn golden_vectors() {
        // (python3 as the oracle: sha256 of json.dumps(doc, sort_keys=True, separators=(",", ":")), first 32 hex)
        let slice = Val::Dict(vec![
            (PStr::U("ways".into()), Val::List(vec![Val::List(vec![s("5"),
                Val::Dict(vec![(PStr::U("railway".into()), s("rail"))])])])),
            (PStr::U("nodes".into()), Val::List(vec![])),
        ]);
        // the rule-1 form keeps its bytes through slice_parts and the old slice_digest
        let old = vec![("osmtags".to_string(), Some(s(OSM))), ("rails".into(), Some(slice.clone())), ("lanes".into(), None)];
        assert_eq!(slice_digest(old).unwrap(), "dfa8a086ecfbe62dc4a3c36fef29a4ee");
        assert_eq!(slice_parts(parts(Part::Slice(slice), Part::Off), false).unwrap(), "dfa8a086ecfbe62dc4a3c36fef29a4ee");
        // (True in a part that is not rails / lanes: the value, as before)
        let t = vec![("osmtags".to_string(), Part::NoWays), ("rails".into(), Part::Off), ("lanes".into(), Part::Off)];
        assert_eq!(slice_parts(t, false).unwrap(), "1371efca0a2e04cfe8b03c44d3f7bac6");
        // a German cell's joinfree slice
        let de = vec![("dedecks".to_string(), Part::Val(s("de-2026"))), ("osmtags".into(), Part::Val(s(OSM))),
                      ("rails".into(), Part::NoWays), ("lanes".into(), Part::NoWays)];
        assert_eq!(slice_parts(de, true).unwrap(), "07d1da1b9ba90aa2911b5076d592f848");
        // a mixed ring's dep (source on / off, both rails and lanes on)
        let a = slice_parts(parts(Part::NoWays, Part::Off), true).unwrap();
        let b = slice_parts(parts(Part::Off, Part::Off), true).unwrap();
        let c = slice_parts(parts(Part::NoWays, Part::NoWays), true).unwrap();
        let sl: Vec<_> = ring(14, 4706, 6245, 1).unwrap().into_iter().enumerate()
            .map(|(i, cell)| (cell, [&a, &b, &c][i % 3].clone())).collect();
        assert_eq!(dep_digest(sl, 16).unwrap(), "34a48f5b2432f351");
        assert_eq!(DEC_SLICE_RULE, 2);
    }

    // merge fixtures: X a plan item at 14/100/100 (ring 2: x, y 98..102), Y a facts item at 14/101/100 (ring 1),
    // V a far plan item (14/200/200), C = 14/101/100 in both X's and Y's rings, D = 14/100/100.
    const X: &str = "p/sig/14_100_100";
    const Y: &str = "f/roads/lanes/{\"a\": 1}/14/101/100";
    const V: &str = "p/sig/14_200_200";
    const Q: &str = "f/roads/gradesep/null/14/102/101";
    const C: &str = "w/14_101_100";
    const D: &str = "w/14_100_100";

    fn km(v: &[(&str, &str)]) -> BTreeMap<String, String> {
        v.iter().map(|(k, h)| (k.to_string(), h.to_string())).collect()
    }

    fn at(base: &str, dep: &str) -> String {
        format!("{base}@{dep}")
    }

    fn sorted(v: &[String]) -> Vec<String> {
        let mut v = v.to_vec();
        v.sort();
        v
    }

    fn run(b: &BTreeMap<String, String>, p: &BTreeMap<String, String>, j: &BTreeMap<String, String>) -> Merge {
        merge(b, p, j, 2, 1).unwrap()
    }

    #[test]
    fn merge_p_equals_b_is_v4() {
        let (x1, y1, v1, x2) = (at(X, "d1"), at(Y, "d2"), at(V, "d4"), at(X, "d3"));
        let b = km(&[(&x1, "h1"), (&y1, "h2"), (&v1, "h4"), (C, "c0"), (D, "e0")]);
        let j = km(&[(&x2, "h3"), (C, "c9"), (D, "e0")]);
        let m = run(&b, &b, &j);
        assert_eq!(m.take_job, sorted(&[x2.clone(), C.into()]));
        assert_eq!(m.keep_parent, sorted(&[v1.clone(), D.into()]));
        assert_eq!(m.superseded, Vec::<String>::new());
        assert_eq!(m.retired, sorted(&[x1.clone(), y1.clone()]));
        // (a job changing no ways: its item replaces the parent's, the rest is kept, nothing retired)
        let j = km(&[(&x2, "h3"), (C, "c0"), (D, "e0")]);
        let m = run(&b, &b, &j);
        assert_eq!(m.take_job, vec![x2]);
        assert_eq!(m.keep_parent, sorted(&[y1, v1, C.into(), D.into()]));
        assert!(m.retired.is_empty() && m.superseded.is_empty());
    }

    #[test]
    fn merge_parent_moved_item_superseded() {
        let (x1, x5, x3, v1) = (at(X, "d1"), at(X, "d5"), at(X, "d3"), at(V, "d4"));
        let b = km(&[(&x1, "h1"), (&v1, "h4"), (D, "e0")]);
        let p = km(&[(&x5, "h5"), (&v1, "h4"), (D, "e0")]);
        let j = km(&[(&x3, "h3"), (D, "e0")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.superseded, vec![x3]);
        assert!(m.take_job.is_empty() && m.retired.is_empty());
        assert_eq!(m.keep_parent, sorted(&[x5, v1, D.into()]));
    }

    #[test]
    fn merge_conflict_cell_keeps_parent_ways() {
        let (x1, x3, y1) = (at(X, "d1"), at(X, "d3"), at(Y, "d2"));
        let b = km(&[(&x1, "h1"), (&y1, "h2"), (C, "c1"), (D, "e0")]);
        let p = km(&[(&x1, "h1"), (&y1, "h2"), (C, "c2"), (D, "e0")]);
        let j = km(&[(&x3, "h3"), (C, "c3"), (D, "e0")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.superseded, vec![x3]);
        assert!(m.take_job.is_empty() && m.retired.is_empty());
        assert_eq!(m.keep_parent, sorted(&[x1, y1, C.into(), D.into()]));
        // (J back at B's ways while P moved on: a conflict too, J read stale ways)
        let (x1, x3) = (at(X, "d1"), at(X, "d3"));
        let j = km(&[(&x3, "h3"), (C, "c1"), (D, "e0")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.superseded, vec![x3]);
        assert!(m.keep_parent.contains(&x1) && m.keep_parent.contains(&C.to_string()));
        // (J equal to P's moved ways: no conflict, nothing changes, J's item taken)
        let j = km(&[(&at(X, "d6"), "h6"), (C, "c2"), (D, "e0")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.take_job, vec![at(X, "d6")]);
        assert!(m.superseded.is_empty() && m.retired.is_empty());
    }

    #[test]
    fn merge_changed_ways_retires_ring() {
        let (x1, y1, v1, v2, q1) = (at(X, "d1"), at(Y, "d2"), at(V, "d4"), at(V, "d7"), at(Q, "dq"));
        // P changed V since B (far from C); J changes C's ways and makes Q
        let b = km(&[(&x1, "h1"), (&y1, "h2"), (&v1, "h4"), (C, "c0"), (D, "e0")]);
        let p = km(&[(&x1, "h1"), (&y1, "h2"), (&v2, "h7"), (C, "c0"), (D, "e0")]);
        let j = km(&[(&q1, "hq"), (C, "c9"), (D, "e0")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.take_job, sorted(&[q1, C.into()]));
        assert_eq!(m.retired, sorted(&[x1, y1]));
        assert_eq!(m.keep_parent, sorted(&[v2, D.into()]));
        assert!(m.superseded.is_empty());
    }

    #[test]
    fn merge_parent_changed_item_beats_job_ways_change() {
        // (PLAN-v6 §1.6's witness: P refreshed Y since B with C's w/ equal; J remakes X and changes C's w/)
        let (x1, x2, y0, y1) = (at(X, "dx"), at(X, "dx2"), at(Y, "dy0"), at(Y, "dy1"));
        let b = km(&[(&x1, "h1"), (&y0, "h2"), (C, "c0"), (D, "e0")]);
        let p = km(&[(&x1, "h1"), (&y1, "h3"), (C, "c0"), (D, "e0")]);
        let j = km(&[(&x2, "h9"), (C, "c9"), (D, "e0")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.keep_parent, sorted(&[x1, y1, C.into(), D.into()]));
        assert_eq!(m.superseded, vec![x2]);
        assert!(m.take_job.is_empty() && m.retired.is_empty());
    }

    #[test]
    fn merge_unchanged_parent_item_still_retired() {
        let (x1, y1, v1, v2, q1) = (at(X, "dx"), at(Y, "dy"), at(V, "dv"), at(V, "dv1"), at(Q, "dq"));
        let b = km(&[(&x1, "h1"), (&y1, "h2"), (&v1, "h4"), (C, "c0"), (D, "e0")]);
        let p = km(&[(&x1, "h1"), (&y1, "h2"), (&v2, "h5"), (C, "c0"), (D, "e0")]);
        let j = km(&[(&q1, "hq"), (C, "c9")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.retired, sorted(&[x1.clone(), y1.clone()]));
        assert_eq!(m.take_job, sorted(&[q1, C.into()]));
        assert_eq!(m.keep_parent, sorted(&[v2, D.into()]));
        // (a parent item whose key B had with other bytes is P-changed too: never retired)
        let p2 = km(&[(&x1, "h1"), (&y1, "hY"), (&v1, "h4"), (C, "c0"), (D, "e0")]);
        let m = run(&b, &p2, &j);
        assert!(m.keep_parent.contains(&y1) && !m.retired.contains(&y1));
    }

    #[test]
    fn merge_superseded_job_retires_nothing() {
        // (Codex tq557 r1 P2-D: the only job item X is superseded by a conflict at C; J also changes D2, a cell of X's
        // ring that lies in the ring of an unchanged parent fact Y2 and outside the newer item Z's: no surviving item
        // needs J's D2, so P's D2 stays and Y2 is kept, not retired with no `lost` verdict)
        const Z: &str = "f/roads/gradesep/null/14/102/101";     // (ring 1: x 101..103, y 100..102; holds C, not D2)
        const Y2: &str = "f/roads/lanes/{\"a\": 1}/14/97/97";   // (ring 1: x, y 96..98; holds D2, not C)
        const D2: &str = "w/14_98_98";                          // (in X's ring 2)
        let (x1, x3, y2, z0, z1) = (at(X, "dx"), at(X, "dx3"), at(Y2, "dy2"), at(Z, "dz0"), at(Z, "dz1"));
        let b = km(&[(&x1, "h1"), (&y2, "hy"), (&z0, "hz0"), (C, "c0"), (D2, "e0")]);
        // (P refreshed Z since B (the newer item): C is a conflict for J's change of it)
        let p = km(&[(&x1, "h1"), (&y2, "hy"), (&z1, "hz1"), (C, "c0"), (D2, "e0")]);
        let j = km(&[(&x3, "h3"), (C, "c9"), (D2, "e9")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.superseded, vec![x3.clone()]);
        assert!(m.take_job.is_empty(), "{:?}", m.take_job);
        assert!(m.retired.is_empty(), "{:?}", m.retired);
        assert_eq!(m.keep_parent, sorted(&[x1.clone(), y2.clone(), z1.clone(), C.into(), D2.into()]));
        // (the same with a conflict of kind (a): P's C moved from B's and J's differs)
        let b = km(&[(&x1, "h1"), (&y2, "hy"), (C, "c0"), (D2, "e0")]);
        let p = km(&[(&x1, "h1"), (&y2, "hy"), (C, "c1"), (D2, "e0")]);
        let m = run(&b, &p, &j);
        assert_eq!(m.superseded, vec![x3.clone()]);
        assert!(m.take_job.is_empty() && m.retired.is_empty(), "{m:?}");
        assert_eq!(m.keep_parent, sorted(&[x1.clone(), y2.clone(), C.into(), D2.into()]));
        // (control: a surviving job item whose ring holds D2 takes it, and the parent items whose rings hold D2 are
        // retired as before)
        let w0 = at("p/sig/14_97_97", "dw");              // (ring 2: 95..99 holds D2, not C)
        let j2 = km(&[(&x3, "h3"), (&w0, "hw"), (C, "c9"), (D2, "e9")]);
        let m = run(&b, &p, &j2);
        assert_eq!(m.superseded, vec![x3]);
        assert_eq!(m.take_job, sorted(&[w0, D2.into()]));
        assert_eq!(m.retired, sorted(&[x1, y2]));
    }

    #[test]
    fn merge_bad_keys_raise() {
        let e = km(&[]);
        for bad in ["x/1", "p/sig/14_1", "p/sig/14_1_2", "f/a/b/null/14/1@d", "w/14_1_2@d", "w/14_a_2",
                    "p/sig/99_1_2@d"] {
            let j = km(&[(bad, "h")]);
            assert!(matches!(merge(&e, &e, &j, 2, 1), Err(E::Value(_))), "{bad}");
            assert!(matches!(merge(&e, &j, &e, 2, 1), Err(E::Value(_))), "{bad}");
        }
    }
}
