//! Pinned facade tables. Validate the original bytes before parsing. Never
//! merge a new document into old state, including on failed replacement.
#![deny(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::cast_precision_loss
)]
use crate::{
    digest::sha256,
    error::{Code::*, Error, Result},
    value::{name, Value},
};
use std::rc::Rc;

pub const RULES: &str = "o3e-facade@1";
pub const RULES_ID: u32 = 1;
#[derive(Default)]
pub struct Tables(Option<Value>);

impl Tables {
    pub fn get(&self) -> Option<&Value> {
        self.0.as_ref()
    }

    pub fn load(&mut self, bytes: &[u8], pin: &[u8; 32]) -> Result<&Value> {
        self.0 = None;
        if sha256(bytes) != *pin {
            return Err(TablesSha.at(0));
        }
        let doc = parse(bytes, true)?;
        schema(&doc).map_err(|_| TablesParse.at(0))?;
        if doc.field("style_version")?.str()? != RULES {
            return Err(RulesVersion.at(0));
        }
        Ok(self.0.insert(doc))
    }
}

fn schema(doc: &Value) -> Result<()> {
    let bad = TablesParse.at(0);
    if doc.field("kind")?.str()? != "o3e-facade-tables@1" {
        return Err(bad);
    }
    doc.field("style_version")?.str()?;
    for key in ["wall_repeat", "oriel_wall_repeat"] {
        for (s, v) in doc.field(key)?.dict()? {
            if name(s)?.is_empty() || v.pair()?.contains(&0.) {
                return Err(bad);
            }
        }
    }
    for (k, cell) in doc.field("cells")?.dict()? {
        name(k)?;
        if cell.list()?.len() != 4 {
            return Err(bad);
        }
        for x in cell.list()? {
            x.num()?;
        }
    }
    for entry in doc.field("stone_boxes")?.list()? {
        let [k, rect @ ..] = entry.list()? else {
            return Err(bad);
        };
        let s = name(k.str()?)?;
        if !s.is_ascii() || !s.starts_with("solid_") || rect.len() != 4 {
            return Err(bad);
        }
        for x in rect {
            x.num()?;
        }
    }
    let c = doc.field("const")?;
    for key in ["WALL_PREFIX", "LIB_PREFIX", "MAT_DETAIL", "MAT_ROOF"] {
        if !name(c.field(key)?.str()?)?.is_ascii() {
            return Err(bad);
        }
    }
    for key in [
        "ROOF_REPEAT",
        "MATCH_COS",
        "PLANE_TOL",
        "BAND_MULLION_W",
        "ORIEL_REVEAL",
    ] {
        c.field(key)?.num()?;
    }
    c.field("ORIEL_CAP")?.pair()?;
    for item in c.field("OPENINGS")?.list()? {
        item.str()?;
    }
    Ok(())
}

/// Strict JSON for the native manifest. Keep the legacy precision and
/// value-count limits specific to the smaller facade tables document.
pub fn parse_manifest(bytes: &[u8]) -> Result<Value> {
    parse(bytes, false)
}

fn parse(bytes: &[u8], tables: bool) -> Result<Value> {
    let mut p = Parser {
        tail: std::str::from_utf8(bytes).map_err(|_| TablesParse.at(0))?,
        len: bytes.len(),
        left: if tables { 1 << 20 } else { 1 << 23 },
        tables,
    };
    if bytes.len() > crate::container::MAX_OBJECT {
        return Err(TablesParse.at(0));
    }
    let doc = p.value(0)?;
    p.space();
    if !p.tail.is_empty() {
        return Err(p.bad());
    }
    Ok(doc)
}

struct Parser<'a> {
    tables: bool,
    tail: &'a str,
    len: usize,
    left: usize,
}

impl Parser<'_> {
    fn bad(&self) -> Error {
        TablesParse.at(self.len.saturating_sub(self.tail.len()))
    }
    fn space(&mut self) {
        self.tail = self.tail.trim_start_matches([' ', '\t', '\r', '\n']);
    }
    fn eat(&mut self, token: &str) -> bool {
        if let Some(tail) = self.tail.strip_prefix(token) {
            self.tail = tail;
            true
        } else {
            false
        }
    }
    fn next(&mut self) -> Result<char> {
        let mut chars = self.tail.chars();
        let ch = chars.next().ok_or_else(|| self.bad())?;
        self.tail = chars.as_str();
        Ok(ch)
    }
    fn hex(&mut self) -> Result<u32> {
        let mut n = 0;
        for _ in 0..4 {
            n = (n << 4) | self.next()?.to_digit(16).ok_or_else(|| self.bad())?;
        }
        Ok(n)
    }
    fn escape(&mut self) -> Result<char> {
        Ok(match self.next()? {
            ch @ ('"' | '/' | '\\') => ch,
            'b' => '\x08',
            'f' => '\x0c',
            'n' => '\n',
            'r' => '\r',
            't' => '\t',
            'u' => {
                let mut n = self.hex()?;
                if (0xd800..=0xdbff).contains(&n) {
                    if !self.eat("\\u") {
                        return Err(self.bad());
                    }
                    let lo = self.hex()?;
                    if !(0xdc00..=0xdfff).contains(&lo) {
                        return Err(self.bad());
                    }
                    n = 0x10000u32
                        .checked_add(((n & 1023) << 10) | (lo & 1023))
                        .ok_or_else(|| self.bad())?;
                }
                char::from_u32(n).ok_or_else(|| self.bad())?
            }
            _ => return Err(self.bad()),
        })
    }
    fn string(&mut self) -> Result<Rc<str>> {
        if !self.eat("\"") {
            return Err(self.bad());
        }
        let mut s = String::new();
        loop {
            let ch = match self.next()? {
                '"' => return Ok(s.into()),
                '\\' => self.escape()?,
                c if c < ' ' => return Err(self.bad()),
                c => c,
            };
            s.push(ch);
        }
    }
    fn digits(&mut self) -> Result<()> {
        let s = self.tail.trim_start_matches(|c: char| c.is_ascii_digit());
        if s.len() == self.tail.len() {
            return Err(self.bad());
        }
        self.tail = s;
        Ok(())
    }
    fn number(&mut self) -> Result<Value> {
        let start = self.tail;
        self.eat("-");
        if !self.eat("0") {
            self.digits()?;
        }
        if self.eat(".") {
            self.digits()?;
        }
        let mantissa = start
            .get(..start.len().saturating_sub(self.tail.len()))
            .ok_or_else(|| self.bad())?;
        if self.tables
            && mantissa
                .bytes()
                .filter(u8::is_ascii_digit)
                .skip_while(|&b| b == b'0')
                .count()
                > 17
        {
            return Err(self.bad());
        }
        if self.eat("e") || self.eat("E") {
            if !self.eat("-") {
                self.eat("+");
            }
            self.digits()?;
        }
        let token = start
            .get(..start.len().saturating_sub(self.tail.len()))
            .ok_or_else(|| self.bad())?;
        let x = token.parse::<f64>().map_err(|_| self.bad())?;
        if !x.is_finite() {
            return Err(self.bad());
        }
        Ok(Value::Num(x))
    }
    fn value(&mut self, depth: usize) -> Result<Value> {
        self.left = self.left.checked_sub(1).ok_or_else(|| self.bad())?;
        if depth > 64 {
            return Err(self.bad());
        }
        let next = depth.saturating_add(1);
        self.space();
        if self.eat("{") {
            let mut fields = Vec::new();
            self.space();
            if !self.eat("}") {
                loop {
                    self.space();
                    let key = self.string()?;
                    if self.tables && fields.iter().any(|(k, _)| k == &key) {
                        return Err(self.bad());
                    }
                    self.space();
                    if !self.eat(":") {
                        return Err(self.bad());
                    }
                    fields.push((key, self.value(next)?));
                    self.space();
                    if self.eat("}") {
                        break;
                    }
                    if !self.eat(",") {
                        return Err(self.bad());
                    }
                }
            }
            if !self.tables {
                // A manifest can have large maps. Check uniqueness without
                // quadratic scans or changing the order of decoded fields.
                let mut keys: Vec<_> = fields.iter().map(|(k, _)| k).collect();
                keys.sort();
                let n = keys.len();
                keys.dedup();
                if keys.len() != n {
                    return Err(self.bad());
                }
            }
            Ok(Value::Dict(fields.into()))
        } else if self.eat("[") {
            let mut values = Vec::new();
            self.space();
            if !self.eat("]") {
                loop {
                    values.push(self.value(next)?);
                    self.space();
                    if self.eat("]") {
                        break;
                    }
                    if !self.eat(",") {
                        return Err(self.bad());
                    }
                }
            }
            Ok(Value::List(values))
        } else if self.tail.starts_with('"') {
            Ok(Value::Str(self.string()?))
        } else if self.eat("null") {
            Ok(Value::Null)
        } else if self.eat("true") {
            Ok(Value::Bool(true))
        } else if self.eat("false") {
            Ok(Value::Bool(false))
        } else {
            self.number()
        }
    }
}
