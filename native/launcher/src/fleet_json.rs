//! Traffic cache JSON is a byte contract. The stamp includes directory order,
//! group insertion order and default separators. Only the marker sorts keys,
//! and only the stock marker is indented. Neither ends in a newline.
use crate::json_number::push_f64;
use std::collections::BTreeMap;
use std::io::Write;

pub struct Car {
    pub front: [f64; 2],
    pub rear: [f64; 2],
    pub length: f64,
    pub width: f64,
    pub model: Option<String>,
    pub source_triangles: u64,
    pub triangles: Vec<u64>,
}

pub enum Fleet<'a> {
    Stock(&'a [String]),
    Agent {
        stock_recipe: u32,
        groups: &'a [(String, Vec<String>)],
    },
}

#[derive(Default)]
struct Json {
    bytes: Vec<u8>,
    pretty: bool,
    depth: usize,
}

impl Json {
    fn text(&mut self, s: &str) {
        let out = &mut self.bytes;
        out.push(b'"');
        if s.bytes()
            .all(|b| matches!(b, 32..=126) && b != b'"' && b != b'\\')
        {
            out.extend_from_slice(s.as_bytes());
        } else {
            // ensure_ascii escapes supplementary characters as surrogate pairs.
            for c in s.encode_utf16() {
                match c {
                    8 => out.extend_from_slice(br"\b"),
                    9 => out.extend_from_slice(br"\t"),
                    10 => out.extend_from_slice(br"\n"),
                    12 => out.extend_from_slice(br"\f"),
                    13 => out.extend_from_slice(br"\r"),
                    34 | 92 => out.extend_from_slice(&[b'\\', c as u8]),
                    32..=126 => out.push(c as u8),
                    _ => write!(out, "\\u{c:04x}").unwrap(),
                }
            }
        }
        out.push(b'"');
    }

    fn indent(&mut self) {
        if self.pretty {
            self.bytes.push(b'\n');
            self.bytes.resize(self.bytes.len() + 2 * self.depth, b' ');
        }
    }

    fn sequence<T>(
        &mut self,
        delimiters: &[u8; 2],
        items: impl IntoIterator<Item = T>,
        mut emit: impl FnMut(&mut Self, T),
    ) {
        self.bytes.push(delimiters[0]);
        self.depth += 1;
        let mut empty = true;
        for value in items {
            if !empty {
                self.bytes.push(b',');
                if !self.pretty {
                    self.bytes.push(b' ');
                }
            }
            self.indent();
            emit(self, value);
            empty = false;
        }
        self.depth -= 1;
        if !empty {
            self.indent();
        }
        self.bytes.push(delimiters[1]);
    }

    fn key(&mut self, name: &str) {
        self.text(name);
        self.bytes.extend_from_slice(b": ");
    }

    // Fixed schema fields are emitted in sorted order. The first key follows
    // the opening brace, subsequent keys follow a complete JSON value.
    fn field(&mut self, name: &str) {
        if self.bytes.last() != Some(&b'{') {
            self.bytes.push(b',');
            if !self.pretty {
                self.bytes.push(b' ');
            }
        }
        self.indent();
        self.key(name);
    }

    fn object(&mut self, emit: impl FnOnce(&mut Self)) {
        self.bytes.push(b'{');
        self.depth += 1;
        emit(self);
        self.depth -= 1;
        self.indent();
        self.bytes.push(b'}');
    }

    fn car(&mut self, car: &Car) {
        self.object(|j| {
            for (key, axle) in [("F", car.front), ("R", car.rear)] {
                j.field(key);
                j.sequence(b"[]", axle, |j, x| push_f64(&mut j.bytes, x));
            }
            j.field("length");
            push_f64(&mut j.bytes, car.length);
            if let Some(model) = &car.model {
                j.field("model");
                j.text(model);
            }
            j.field("sourceTriangles");
            write!(j.bytes, "{}", car.source_triangles).unwrap();
            j.field("triangles");
            j.sequence(b"[]", &car.triangles, |j, n| {
                write!(j.bytes, "{n}").unwrap()
            });
            j.field("width");
            push_f64(&mut j.bytes, car.width);
        });
    }
}

/// The caller supplies sorted (path, size, CRC) rows, including duplicates.
pub fn stamp<S: AsRef<str>>(
    recipe: u32,
    version: u32,
    word: u32,
    fleet: Fleet<'_>,
    rows: &[(S, u64, u32)],
) -> Vec<u8> {
    let mut j = Json::default();
    j.bytes.reserve(rows.len() * 64);
    write!(j.bytes, "[{recipe}, ").unwrap();
    if let Fleet::Agent { stock_recipe, .. } = fleet {
        write!(j.bytes, "{stock_recipe}, ").unwrap();
    }
    write!(j.bytes, "{version}, {word}, ").unwrap();
    let names = |j: &mut Json, name: &String| j.text(name);
    match fleet {
        Fleet::Stock(keys) => j.sequence(b"[]", keys, names),
        Fleet::Agent { groups, .. } => j.sequence(b"{}", groups, |j, (name, keys)| {
            j.key(name);
            j.sequence(b"[]", keys, names);
        }),
    }
    j.bytes.extend_from_slice(b", ");
    j.sequence(b"[]", rows, |j, (path, size, crc)| {
        j.bytes.push(b'[');
        j.text(path.as_ref());
        write!(j.bytes, ", {size}, {crc}]").unwrap();
    });
    j.bytes.push(b']');
    j.bytes
}

pub fn manifest(
    recipe: u32,
    stamp: &str,
    files: &BTreeMap<String, String>,
    cars: &BTreeMap<String, Car>,
    pretty: bool,
) -> Vec<u8> {
    let mut j = Json {
        pretty,
        ..Json::default()
    };
    j.object(|j| {
        j.field("cars");
        j.sequence(b"{}", cars, |j, (key, value)| {
            j.key(key);
            j.car(value);
        });
        j.field("files");
        j.sequence(b"{}", files, |j, (key, value)| {
            j.key(key);
            j.text(value);
        });
        j.field("recipe");
        write!(j.bytes, "{recipe}").unwrap();
        j.field("stamp");
        j.text(stamp);
    });
    j.bytes
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn directory_bytes() {
        let groups = [("z".into(), vec!["\n".into()]), ("a".into(), vec![])];
        let fleet = Fleet::Agent {
            stock_recipe: 2,
            groups: &groups,
        };
        let rows = [("🔦\u{7f}", 0, u32::MAX)];
        assert_eq!(
            stamp(1, 743, 12, fleet, &rows),
            br#"[1, 2, 743, 12, {"z": ["\n"], "a": []}, [["\ud83d\udd26\u007f", 0, 4294967295]]]"#
        );
    }

    #[test]
    fn empty_containers_stay_inline() {
        assert_eq!(
            manifest(2, "x", &BTreeMap::new(), &BTreeMap::new(), true),
            br#"{
  "cars": {},
  "files": {},
  "recipe": 2,
  "stamp": "x"
}"#
        );
    }

    #[test]
    fn axle_precision() {
        let car = Car {
            front: [-0.0, 1e-5],
            rear: [1e16, 0.3],
            length: 4.0,
            width: 1.8,
            model: None,
            source_triangles: 31,
            triangles: vec![31, 12],
        };
        let mut j = Json::default();
        j.car(&car);
        assert_eq!(j.bytes,br#"{"F": [-0.0, 1e-05], "R": [1e+16, 0.3], "length": 4.0, "sourceTriangles": 31, "triangles": [31, 12], "width": 1.8}"#);
    }
}
