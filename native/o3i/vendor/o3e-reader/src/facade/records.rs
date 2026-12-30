//! FACD, FMAT and ancillary IDS all use the same columnar document codec.
use super::{extent, split, unzig, Stream};
use crate::{
    error::{Code::*, Result},
    streams::{size, sum, vec_for},
    value::{name, Field, Value},
};
use std::rc::Rc;

const POW10: [f64; 16] = [
    1., 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15,
];

fn strings(s: &mut Stream<'_>) -> Result<Vec<Rc<str>>> {
    let mut lens = vec_for(s.left)?;
    while s.left != 0 {
        lens.push(s.index()?);
    }
    let mut out = vec_for(lens.len())?;
    for n in lens {
        u32::try_from(sum(s.data.position(), n)?).map_err(|_| Count.at(0))?;
        let b = s.data.take(n).map_err(|_| RecordStream.at(0))?;
        let text = std::str::from_utf8(b).map_err(|_| RecordStream.at(0))?;
        out.push(Rc::from(text.strip_prefix('\u{feff}').unwrap_or(text)));
    }
    if !s.done() {
        return Err(RecordStream.at(0));
    }
    Ok(out)
}

type Shape = Vec<Rc<str>>;
fn shapes(s: &mut Stream<'_>, strings: &[Rc<str>]) -> Result<Vec<Shape>> {
    let mut out = Vec::new();
    while s.left != 0 {
        let n = s.index()?;
        let end = sum(n, 1)?;
        if u32::try_from(end).is_err() {
            return Err(Count.at(0));
        }
        if n > s.left {
            return Err(RecordStream.at(0));
        }
        let mut keys = vec_for(n)?;
        for _ in 0..n {
            let key = strings.get(s.index()?).ok_or(RecordStream.at(0))?;
            if &**key == "__proto__" {
                return Err(RecordToken.at(0));
            }
            keys.push(key.clone());
        }
        // (sorted: a shape may have hundreds of thousands of keys)
        let mut order: Vec<&str> = keys.iter().map(|k| &**k).collect();
        order.sort();
        if order.iter().zip(order.iter().skip(1)).any(|(a, b)| a == b) {
            return Err(RecordToken.at(0));
        }
        out.push(keys);
    }
    if !s.done() {
        return Err(RecordStream.at(0));
    }
    Ok(out)
}

struct Column {
    path: String,
    acc: f64,
}
struct Seen {
    path: String,
    entries: Vec<(Rc<[Field]>, usize)>,
}
struct Walk<'a, 'b> {
    tok: &'a mut Stream<'b>,
    lens: &'a mut Stream<'b>,
    shape: &'a mut Stream<'b>,
    refs: &'a mut Stream<'b>,
    raw: &'a mut Stream<'b>,
    columns: &'a mut [Stream<'b>],
    paths: Vec<Column>,
    seen: Vec<Seen>,
    strings: Vec<Rc<str>>,
    path_bytes: usize,
    slots: usize,
}

impl Walk<'_, '_> {
    fn save_path(&mut self, path: &str) -> Result<String> {
        self.path_bytes = sum(self.path_bytes, path.len())?;
        if self.path_bytes > crate::container::MAX_OBJECT {
            return Err(Budget.at(0));
        }
        Ok(path.to_owned())
    }

    fn column(&mut self, path: &mut String, kind: usize) -> Result<(usize, u64)> {
        let before = path.len();
        path.push_str(if kind == 8 { "\x01n" } else { "\x01s" });
        let i = self
            .paths
            .iter()
            .position(|p| p.path == *path)
            .unwrap_or(self.paths.len());
        let stream = self.columns.get(i).ok_or(RecordStream.at(0))?;
        if stream.kind != kind {
            return Err(RecordStream.at(0));
        }
        if i == self.paths.len() {
            let path = self.save_path(path)?;
            self.paths.push(Column { path, acc: 0. });
        }
        path.truncate(before);
        Ok((
            i,
            self.columns.get_mut(i).ok_or(RecordStream.at(0))?.take()?,
        ))
    }

    // Charge immediate children before allocating, including pending siblings of
    // every ancestor. A list length can never cause more storage than tokens.
    fn reserve(&mut self, n: usize) -> Result<()> {
        self.slots = self.slots.checked_sub(n).ok_or(Count.at(0))?;
        Ok(())
    }

    // Track the height of each shared subtree too. An embedded NUL in a
    // dictionary key can alias a path with more components. Otherwise a
    // shallow wire document could build an unbounded recursive drop chain.
    fn walk(
        &mut self,
        shapes: &[Shape],
        path: &mut String,
        depth: usize,
    ) -> Result<(Value, usize)> {
        if depth > 64 {
            return Err(RecordToken.at(0));
        }
        let next = sum(depth, 1)?;
        let base = path.len();
        let mut height = 0;
        let value = match self.tok.take()? {
            0 => Value::Null,
            1 => Value::Bool(false),
            2 => Value::Bool(true),
            t @ (3 | 9..=24) => {
                let (i, z) = self.column(path, 8)?;
                let col = self.paths.get_mut(i).ok_or(RecordStream.at(0))?;
                col.acc += unzig(z);
                let d = size(t.saturating_sub(9))?;
                let scale = *POW10.get(d).ok_or(RecordToken.at(0))?;
                Value::Num(col.acc / scale)
            }
            4 => {
                self.raw.left = self.raw.left.checked_sub(1).ok_or(RecordStream.at(0))?;
                let x = f64::from_le_bytes(self.raw.data.array()?);
                if !x.is_finite() {
                    return Err(RecordToken.at(0));
                }
                Value::Num(x)
            }
            5 => {
                let (_, s) = self.column(path, 9)?;
                Value::Str(self.strings.get(size(s)?).ok_or(RecordToken.at(0))?.clone())
            }
            6 => {
                let n = self.lens.index()?;
                self.reserve(n)?;
                let mut list = vec_for(n)?;
                path.push_str("\0*");
                for _ in 0..n {
                    let (item, h) = self.walk(shapes, path, next)?;
                    if h >= height {
                        height = sum(h, 1)?;
                    }
                    list.push(item);
                }
                path.truncate(base);
                Value::List(list)
            }
            7 => {
                let r = self.refs.index()?;
                let (dict, h) = self
                    .seen
                    .iter()
                    .find(|p| p.path == *path)
                    .and_then(|p| p.entries.get(r))
                    .ok_or(RecordToken.at(0))?;
                height = *h;
                if sum(depth, height)? > 64 {
                    return Err(RecordToken.at(0));
                }
                Value::Dict(dict.clone())
            }
            8 => {
                let keys = shapes.get(self.shape.index()?).ok_or(RecordToken.at(0))?;
                self.reserve(keys.len())?;
                let mut fields = vec_for(keys.len())?;
                for key in keys {
                    if sum(sum(base, 1)?, key.len())? > crate::container::MAX_OBJECT {
                        return Err(Budget.at(0));
                    }
                    path.push('\0');
                    path.push_str(key);
                    let (value, h) = self.walk(shapes, path, next)?;
                    if h >= height {
                        height = sum(h, 1)?;
                    }
                    path.truncate(base);
                    fields.push((key.clone(), value));
                }
                // A descendant always has a strictly longer path, even with
                // embedded separators. Registration here preserves slot order.
                let dict: Rc<[Field]> = fields.into();
                let i = self
                    .seen
                    .iter()
                    .position(|p| p.path == *path)
                    .unwrap_or(self.seen.len());
                if i == self.seen.len() {
                    let path = self.save_path(path)?;
                    self.seen.push(Seen {
                        path,
                        entries: Vec::new(),
                    });
                }
                self.seen
                    .get_mut(i)
                    .ok_or(RecordToken.at(0))?
                    .entries
                    .push((dict.clone(), height));
                Value::Dict(dict)
            }
            _ => return Err(RecordToken.at(0)),
        };
        Ok((value, height))
    }
}

pub fn decode(bytes: &[u8]) -> Result<Value> {
    let mut streams = split(bytes, 7, RecordStream)?;
    let [tok, lens, shape, refs, flat, text, raw, columns @ ..] = streams.as_mut_slice() else {
        return Err(RecordStream.at(0));
    };
    if extent(raw.left, 8)? != raw.data.remaining() {
        return Err(RecordStream.at(0));
    }
    // Cap memory amplification independently of platform word size.
    if tok.left > 1 << 20 || flat.left > 1 << 20 || text.left > 1 << 20 {
        return Err(Budget.at(0));
    }
    let strings = strings(text)?;
    let shapes = shapes(flat, &strings)?;
    let slots = tok.left.checked_sub(1).ok_or(RecordStream.at(0))?;
    let mut w = Walk {
        tok,
        lens,
        shape,
        refs,
        raw,
        columns,
        paths: Vec::new(),
        seen: Vec::new(),
        strings,
        path_bytes: 0,
        slots,
    };
    let (value, _) = w.walk(&shapes, &mut String::new(), 0)?;
    if w.paths.len() != w.columns.len() || !streams.iter().all(Stream::done) {
        return Err(RecordStream.at(0));
    }
    Ok(value)
}

pub fn facd(bytes: &[u8]) -> Result<Value> {
    let doc = decode(bytes)?;
    for l in doc.field("layouts")?.list()? {
        l.dict()?;
    }
    Ok(doc)
}

pub fn ids(bytes: &[u8]) -> Result<Value> {
    decode(bytes)
}

pub fn fmat(bytes: &[u8], count: usize) -> Result<Value> {
    let doc = decode(bytes)?;
    let buildings = doc.field("b")?.list()?;
    if buildings.len() != count {
        return Err(RecordMismatch.at(0));
    }
    let lib = doc.field("lib")?;
    if lib.field("stone_repeat")?.pair()?.contains(&0.) {
        return Err(RecordShape.at(0));
    }
    for (key, v) in lib.field("uv_scale")?.dict()? {
        name(key)?;
        v.pair()?;
    }
    for b in buildings {
        if let Some(mats) = b.get("mats")? {
            if !matches!(mats, Value::Null) {
                for (key, v) in mats.dict()? {
                    name(key)?;
                    Value::name_or(Some(v), "")?;
                }
            }
        }
        Value::name_or(b.get("roof")?, "")?;
    }
    Ok(doc)
}

#[test]
fn many_keys_in_one_shape() -> Result<()> {
    // Compared one with another these take minutes.
    let names: Vec<Rc<str>> = (0..200_000).map(|i| Rc::from(format!("k{i}"))).collect();
    let read = |ids: &[u32]| {
        let mut bytes = Vec::new();
        for mut v in std::iter::once(200_000).chain(ids.iter().copied()) {
            while v > 127 {
                bytes.push(v.to_le_bytes()[0] | 128);
                v >>= 7;
            }
            bytes.push(v.to_le_bytes()[0]);
        }
        let mut s = Stream {
            kind: 0,
            left: ids.len() + 1,
            data: crate::bytes::Reader::new(&bytes),
        };
        shapes(&mut s, &names)
    };
    let mut ids: Vec<u32> = (0..200_000).collect();
    assert_eq!(read(&ids)?, [names.clone()]);
    ids[199_999] = 0;
    assert_eq!(read(&ids).err(), Some(RecordToken.at(0)));
    Ok(())
}
