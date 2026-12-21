//! The MessagePack subset used by CDAE. Strings and vectors borrow the input
//! until a caller explicitly requests an owned value.
pub type Result<T> = std::result::Result<T, String>;
#[derive(Debug)]
pub enum Value<'a> {
    Int(i128),
    Float(f64),
    Nil,
    Bool(bool),
    Bytes(&'a [u8]),
    Text(&'a [u8]),
    Array(Vec<Self>),
    Map(Vec<(Self, Self)>),
}

pub struct Reader<'a> {
    pub data: &'a [u8],
    pub at: usize,
}

impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let bytes = self
            .data
            .get(self.at..)
            .and_then(|tail| tail.get(..n))
            .ok_or("truncated body")?;
        self.at += n;
        Ok(bytes)
    }
    fn uint(&mut self, n: usize) -> Result<u64> {
        let mut out = 0;
        for &b in self.take(n)? {
            out = (out << 8) | u64::from(b);
        }
        Ok(out)
    }
    pub fn next(&mut self) -> Result<Value<'a>> {
        self.read(0)
    }
    fn read(&mut self, depth: usize) -> Result<Value<'a>> {
        use Value::*;
        if depth > 128 {
            return Err("shape metadata nested too deeply".into());
        }
        let at = self.at;
        let t = self.take(1)?[0];
        Ok(match t {
            0..=127 => Int(i128::from(t)),
            224..=255 => Int(i128::from(t as i8)),
            0xc0 => Nil,
            0xc2 | 0xc3 => Bool(t == 0xc3),
            0xca => Float(f32::from_bits(self.uint(4)? as u32) as f64),
            0xcb => Float(f64::from_bits(self.uint(8)?)),
            0xcc..=0xcf => Int(i128::from(self.uint(1 << (t - 0xcc))?)),
            0xd0..=0xd3 => {
                let n = 1 << (t - 0xd0);
                let shift = 64 - n * 8;
                Int(i128::from(((self.uint(n)? << shift) as i64) >> shift))
            }
            0xa0..=0xbf => Text(self.take(usize::from(t & 31))?),
            0xd9..=0xdb => {
                let n = self.uint(1 << (t - 0xd9))? as usize;
                Text(self.take(n)?)
            }
            0xc4..=0xc6 => {
                let n = self.uint(1 << (t - 0xc4))? as usize;
                Bytes(self.take(n)?)
            }
            0x90..=0x9f | 0xdc | 0xdd => {
                let n = if t < 0xdc {
                    usize::from(t & 15)
                } else {
                    self.uint(2 << (t - 0xdc))? as usize
                };
                if n > self.data.len() - self.at {
                    return Err("truncated body".into());
                }
                let mut items = Vec::new();
                for _ in 0..n {
                    items.push(self.read(depth + 1)?);
                }
                Array(items)
            }
            0x80..=0x8f | 0xde | 0xdf => {
                let n = if t < 0xde {
                    usize::from(t & 15)
                } else {
                    self.uint(2 << (t - 0xde))? as usize
                };
                if n > (self.data.len() - self.at) / 2 {
                    return Err("truncated body".into());
                }
                let mut items = Vec::new();
                for _ in 0..n {
                    items.push((self.read(depth + 1)?, self.read(depth + 1)?));
                }
                Map(items)
            }
            _ => return Err(format!("unsupported msgpack type 0x{t:02x} at {at}")),
        })
    }

    pub fn int(&mut self) -> Result<i64> {
        match self.next()? {
            Value::Int(n) => n
                .try_into()
                .map_err(|_| "integer outside shape range".into()),
            Value::Float(f)
                if f.fract() == 0.0 && f >= i64::MIN as f64 && f < -(i64::MIN as f64) =>
            {
                Ok(f as i64)
            }
            _ => Err("expected int".into()),
        }
    }
    pub fn float(&mut self) -> Result<f64> {
        numeric(self.next()?)
    }
    pub fn floats<const N: usize>(&mut self) -> Result<[f64; N]> {
        let mut out = [0.; N];
        if let Value::Array(items) = self.next()? {
            if items.len() == N {
                for (x, v) in out.iter_mut().zip(items) {
                    *x = numeric(v)?;
                }
                return Ok(out);
            }
        }
        Err(format!("expected {N} numbers"))
    }
    pub fn vector(&mut self) -> Result<(usize, usize, &'a [u8])> {
        let n = usize::try_from(self.int()?).map_err(|_| "negative vector count")?;
        let size = usize::try_from(self.int()?).map_err(|_| "negative vector width")?;
        match self.next()? {
            Value::Bytes(data) if n.checked_mul(size) == Some(data.len()) => Ok((n, size, data)),
            Value::Bytes(_) => Err(format!("bad vector ({n} x {size}, bytes)")),
            _ => Err("expected binary vector".into()),
        }
    }
}
fn numeric(v: Value<'_>) -> Result<f64> {
    match v {
        Value::Int(i) => Ok(i as f64),
        Value::Float(x) => Ok(x),
        _ => Err("expected number".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn offsets_and_sign_extension() {
        let mut r = Reader {
            data: &[0xd0, 128, 0xd1, 255, 255, 0xff, 0xca, 0x3f, 128, 0, 0],
            at: 0,
        };
        assert_eq!(r.int().unwrap(), -128);
        assert_eq!(r.int().unwrap(), -1);
        assert_eq!(r.int().unwrap(), -1);
        assert_eq!(r.float().unwrap(), 1.);
        assert_eq!(r.at, r.data.len());
    }
    #[test]
    fn truncated_vectors_and_lengths() {
        for data in [
            &[0xc6, 255, 255, 255, 255][..],
            &[0xdc, 255, 255],
            &[0xca, 1, 2, 3],
            &[0x91; 130],
        ] {
            assert!(Reader { data, at: 0 }.next().is_err());
        }
        assert!(Reader {
            data: &[1, 12, 0xc4, 0],
            at: 0
        }
        .vector()
        .is_err());
    }
}
