//! Overture place tags from a decompressed vector tile. All payloads borrow
//! the input. Defer feature parsing until the entire layer table is known.
use std::borrow::Cow;
pub type Result<T> = std::result::Result<T, &'static str>;

// Python permits all seven bits of the tenth terminating byte. In particular
// a malformed tag index must not wrap to a valid u64 index.
pub fn varint(bytes: &[u8], pos: &mut usize) -> Result<u128> {
    let mut v = 0;
    for shift in (0..70).step_by(7) {
        let b = *bytes.get(*pos).ok_or("truncated varint")?;
        *pos += 1;
        v |= ((b & 127) as u128) << shift;
        if b < 128 {
            return Ok(v);
        }
    }
    Err("varint too long")
}

#[derive(Debug, PartialEq)]
pub enum Item<'a> {
    Num(u128),
    Bytes(&'a [u8]),
}
use Item::*;
type Field<'a> = (u128, u8, Item<'a>);
pub fn field<'a>(buf: &'a [u8], pos: &mut usize) -> Result<Field<'a>> {
    let k = varint(buf, pos)?;
    let wire = (k & 7) as u8;
    let value = match wire {
        0 => Num(varint(buf, pos)?),
        1 | 2 | 5 => {
            let length = match wire {
                2 => {
                    let n = varint(buf, pos)?;
                    if n > (buf.len() - *pos) as u128 {
                        return Err("truncated field");
                    }
                    n as usize
                }
                1 => 8,
                _ => 4,
            };
            // Fixed-width payloads can be short. Only the value reader
            // raises for a short float or double, other consumers skip it.
            let start = *pos;
            *pos += length;
            Bytes(&buf[start..buf.len().min(*pos)])
        }
        3 => return Err("wire type 3"),
        4 => return Err("wire type 4"),
        6 => return Err("wire type 6"),
        _ => return Err("wire type 7"),
    };
    Ok((k >> 3, wire, value))
}

fn fields(buf: &[u8]) -> impl Iterator<Item = Result<Field<'_>>> {
    let mut i = 0;
    std::iter::from_fn(move || (i < buf.len()).then(|| field(buf, &mut i)))
}
#[derive(Debug, PartialEq)]
pub enum Value<'a> {
    Text(Cow<'a, str>),
    Real(f64),
    Int(i128),
    Bool(bool),
    Empty,
}
pub fn value(buf: &[u8]) -> Result<Value<'_>> {
    for f in fields(buf) {
        return Ok(match f? {
            (1, 2, Bytes(b)) => Value::Text(String::from_utf8_lossy(b)),
            (2, 5, Bytes(b)) => {
                Value::Real(f32::from_le_bytes(b.try_into().map_err(|_| "truncated float")?) as f64)
            }
            (3, 1, Bytes(b)) => Value::Real(f64::from_le_bytes(
                b.try_into().map_err(|_| "truncated double")?,
            )),
            (4 | 5, 0, Num(v)) => Value::Int(v as i128),
            (6, 0, Num(v)) => Value::Int(((v >> 1) as i128) ^ -((v & 1) as i128)),
            (7, 0, Num(v)) => Value::Bool(v != 0),
            _ => continue,
        });
    }
    Ok(Value::Empty)
}

#[derive(Default)]
pub struct Layer<'a> {
    pub name: Option<Cow<'a, str>>,
    pub keys: Vec<Cow<'a, str>>,
    pub values: Vec<Value<'a>>,
    pub features: Vec<&'a [u8]>,
}
fn layer(buf: &[u8]) -> Result<Layer<'_>> {
    let mut l = Layer::default();
    for f in fields(buf) {
        if let (key, 2, Bytes(b)) = f? {
            match key {
                1 => l.name = Some(String::from_utf8_lossy(b)),
                2 => l.features.push(b),
                3 => l.keys.push(String::from_utf8_lossy(b)),
                4 => l.values.push(value(b)?),
                _ => {}
            }
        }
    }
    Ok(l)
}
pub fn layers(buf: &[u8]) -> impl Iterator<Item = Result<Layer<'_>>> {
    fields(buf).filter_map(|f| match f {
        Ok((3, 2, Bytes(b))) => Some(layer(b)),
        Err(e) => Some(Err(e)),
        _ => None,
    })
}

/// Fill one reusable vector. An unmatched final key is discarded at the
/// end of each packed field. Validate every index, including dangling ones.
pub fn tags(
    feature: &[u8],
    keys: usize,
    vals: usize,
    output: &mut Vec<(usize, usize)>,
) -> Result<()> {
    output.clear();
    for f in fields(feature) {
        if let (2, 2, Bytes(b)) = f? {
            let mut pos = 0;
            while pos < b.len() {
                let key = varint(b, &mut pos)?;
                if pos == b.len() {
                    break;
                }
                let val = varint(b, &mut pos)?;
                if key < keys as u128 && val < vals as u128 {
                    output.push((key as usize, val as usize))
                }
            }
        }
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn full_width() {
        let mut b = [255; 10];
        assert_eq!(varint(&b, &mut 0), Err("varint too long"));
        b[9] = 127;
        assert_eq!(varint(&b, &mut 0), Ok((1 << 70) - 1));
        assert_eq!(varint(&b[..9], &mut 0), Err("truncated varint"));
    }
    #[test]
    fn packed() {
        let mut out = vec![(3, 3)];
        tags(&[18, 3, 0, 1, 1, 18, 3, 1, 0, 0], 2, 2, &mut out).unwrap();
        assert_eq!(out, [(0, 1), (1, 0)]);
        tags(
            &[18, 11, 128, 128, 128, 128, 128, 128, 128, 128, 128, 2, 0],
            2,
            2,
            &mut out,
        )
        .unwrap();
        assert!(out.is_empty());
        assert_eq!(tags(&[18, 1, 128], 2, 2, &mut out), Err("truncated varint"));
    }
    #[test]
    fn first_value() {
        assert_eq!(value(&[48, 3, 7]), Ok(Value::Int(-2)));
        assert_eq!(value(&[21]), Err("truncated float"));
        assert_eq!(value(&[25, 1]), Err("truncated double"));
        assert_eq!(value(&[9]), Ok(Value::Empty));
        assert_eq!(value(&[10, 1, 255]), Ok(Value::Text("�".into())));
    }
    #[test]
    fn error_order() {
        assert_eq!(
            layers(&[26, 3, 34, 1, 21, 7]).next().unwrap().err(),
            Some("truncated float")
        );
        assert_eq!(field(&[10, 5], &mut 0), Err("truncated field"));
    }
}
