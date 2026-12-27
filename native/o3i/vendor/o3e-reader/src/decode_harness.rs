//! Canonical diagnostic serialization, shared by native and wasm. Counts are
//! u32 LE, numbers are 16 lowercase hex digits, strings are UTF-8.
use crate::{
    bytes::Reader,
    container::MAX_OBJECT,
    error::{Code::*, Result},
    facade::{records, shell},
    streams::{size, sum},
    tables::Tables,
    tile::Tile,
    value::{present, truthy, Value},
};
use std::io::Write;

#[derive(Default)]
struct Writer(Vec<u8>);
impl Writer {
    fn room(&self, n: usize) -> Result<()> {
        if sum(self.0.len(), n)? > MAX_OBJECT {
            return Err(Budget.at(0));
        }
        Ok(())
    }
    fn start(&mut self, tag: u8, n: usize) -> Result<()> {
        self.room(5)?;
        self.0.push(tag);
        self.0
            .extend_from_slice(&u32::try_from(n).map_err(|_| Count.at(0))?.to_le_bytes());
        Ok(())
    }
    fn num(&mut self, n: f64) -> Result<()> {
        self.room(17)?;
        write!(self.0, "n{:016x}", n.to_bits()).map_err(|_| Allocation.at(0))
    }
    fn string(&mut self, s: &str) -> Result<()> {
        self.start(b's', s.len())?;
        self.room(s.len())?;
        self.0.extend_from_slice(s.as_bytes());
        Ok(())
    }
    fn nums(&mut self, a: &[f64]) -> Result<()> {
        self.start(b'[', a.len())?;
        for &x in a {
            self.num(x)?;
        }
        Ok(())
    }
    fn value(&mut self, v: &Value) -> Result<()> {
        self.room(1)?;
        match v {
            Value::Null => self.0.push(b'-'),
            Value::Bool(b) => self.0.push(if *b { b't' } else { b'f' }),
            Value::Num(x) => self.num(*x)?,
            Value::Str(s) => self.string(s)?,
            Value::List(a) => {
                self.start(b'[', a.len())?;
                for item in a {
                    self.value(item)?;
                }
            }
            Value::Dict(d) => {
                self.start(b'{', d.len())?;
                let mut order: Vec<_> = d.iter().collect();
                order.sort_by(|a, b| a.0.cmp(&b.0));
                for (k, v) in order {
                    self.string(k)?;
                    self.value(v)?;
                }
            }
        }
        Ok(())
    }
    fn shells(&mut self, shells: &[shell::Shell]) -> Result<()> {
        self.start(b'[', shells.len())?;
        for b in shells {
            self.start(b'{', 3)?;
            self.string("restRoof")?;
            self.nums(&b.rest_roof)?;
            self.string("restWall")?;
            self.nums(&b.rest_wall)?;
            self.string("segs")?;
            self.start(b'[', b.segs.len())?;
            for s in &b.segs {
                self.start(b'{', 3)?;
                self.string("d")?;
                self.num(s.d)?;
                self.string("n")?;
                self.nums(&s.n)?;
                self.string("src")?;
                self.nums(&s.src)?;
            }
        }
        Ok(())
    }
    fn helpers(&mut self) -> Result<()> {
        use Value::*;
        let values = [
            Null,
            Bool(false),
            Bool(true),
            Num(0.),
            Num(-0.),
            Num(1.),
            Num(-2.),
            Num(f64::NAN),
            Str("".into()),
            Str("x".into()),
            List(vec![]),
            List(vec![Null]),
            Dict(vec![].into()),
            Dict(vec![("x".into(), Null)].into()),
        ];
        for v in std::iter::once(None).chain(values.iter().map(Some)) {
            self.value(&Bool(truthy(v)))?;
            self.value(&Bool(present(v)))?;
        }
        let obj = Dict(vec![("x".into(), Null)].into());
        self.value(obj.get_or("x", &Bool(true))?)?;
        self.value(obj.get_or("y", &Bool(true))?)?;
        for v in [
            None,
            Some(&Null),
            Some(&Str("".into())),
            Some(&Str("a".into())),
        ] {
            self.string(Value::name_or(v, "key")?)?;
        }
        for v in [
            None,
            Some(&Null),
            Some(&List(vec![])),
            Some(&List(vec![Null])),
        ] {
            self.start(b'[', Value::list_or_empty(v)?.len())?;
            for x in Value::list_or_empty(v)? {
                self.value(x)?;
            }
        }
        Ok(())
    }
}
fn field<'a>(r: &mut Reader<'a>) -> Result<&'a [u8]> {
    let n = size(u64::from(r.u32()?))?;
    r.take(n)
}
pub fn run(frame: &[u8]) -> Result<Vec<u8>> {
    let mut r = Reader::new(frame);
    let mut out = Writer::default();
    let mode = r.u8()?;
    match mode {
        b'W' | b'Q' | b'R' | b'U' => return walls::run(r, mode),
        b'H' => out.helpers()?,
        b'A' => out.value(&records::facd(field(&mut r)?)?)?,
        b'I' => out.value(&records::ids(field(&mut r)?)?)?,
        b'M' => {
            let count = size(u64::from(r.u32()?))?;
            out.value(&records::fmat(field(&mut r)?, count)?)?;
        }
        b'S' => {
            let doc = records::facd(field(&mut r)?)?;
            let layouts = doc.field("layouts")?.list()?;
            out.shells(&shell::decode(field(&mut r)?, layouts)?)?;
        }
        b'T' => {
            let mut tables = Tables::default();
            while r.remaining() != 0 {
                let pin = r.array()?;
                let bytes = field(&mut r)?;
                if let Err(e) = tables.load(bytes, &pin) {
                    if tables.get().is_some() {
                        return Err(Argument.at(0));
                    }
                    return Err(e);
                }
            }
            out.value(tables.get().ok_or(Argument.at(0))?)?;
        }
        b'C' | b'D' => return walls::integrated(r, mode),
        b'E' => {
            let layout = r.u8()?;
            let root = r.array()?;
            let (tile, _) = Tile::begin_layout(field(&mut r)?, &root, 2, 524288, false, layout, 0)?;
            return tile.finish();
        }
        _ => return Err(Argument.at(0)),
    }
    crate::streams::end(&r)?;
    Ok(out.0)
}
mod walls;
