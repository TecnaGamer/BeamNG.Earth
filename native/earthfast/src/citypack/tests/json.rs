//! A small JSON reader for the geometry fixtures (keys in file order) and helpers to compare rings.
#![allow(dead_code)]
use crate::citypack::geom::P;

#[derive(Debug, Clone)]
pub enum J {
    Null,
    Bool(bool),
    Num(f64),
    Str(String),
    Arr(Vec<J>),
    Obj(Vec<(String, J)>),
}

impl J {
    pub fn get(&self, k: &str) -> Option<&J> {
        match self {
            J::Obj(v) => v.iter().find(|(n, _)| n == k).map(|(_, x)| x),
            _ => None,
        }
    }
    pub fn arr(&self) -> &[J] {
        match self {
            J::Arr(v) => v,
            _ => panic!("not an array: {:?}", self),
        }
    }
    pub fn f(&self) -> f64 {
        match self {
            J::Num(x) => *x,
            _ => panic!("not a number: {:?}", self),
        }
    }
    pub fn b(&self) -> bool {
        match self {
            J::Bool(x) => *x,
            _ => panic!("not a bool"),
        }
    }
    pub fn s(&self) -> &str {
        match self {
            J::Str(x) => x,
            _ => panic!("not a string"),
        }
    }
    pub fn pt(&self) -> P {
        (self.arr()[0].f(), self.arr()[1].f())
    }
    pub fn ring(&self) -> Vec<P> {
        self.arr().iter().map(|q| q.pt()).collect()
    }
    pub fn opt_ring(&self) -> Option<Vec<P>> {
        match self {
            J::Null => None,
            x => Some(x.ring()),
        }
    }
    pub fn is_null(&self) -> bool {
        matches!(self, J::Null)
    }
}

pub fn parse(s: &str) -> J {
    let b = s.as_bytes();
    let mut i = 0;
    let v = value(b, &mut i);
    v
}

fn ws(b: &[u8], i: &mut usize) {
    while *i < b.len() && (b[*i] as char).is_whitespace() {
        *i += 1;
    }
}

fn value(b: &[u8], i: &mut usize) -> J {
    ws(b, i);
    match b[*i] {
        b'{' => {
            *i += 1;
            let mut v = Vec::new();
            loop {
                ws(b, i);
                if b[*i] == b'}' {
                    *i += 1;
                    return J::Obj(v);
                }
                if b[*i] == b',' {
                    *i += 1;
                    continue;
                }
                let k = match value(b, i) {
                    J::Str(k) => k,
                    _ => panic!("key"),
                };
                ws(b, i);
                assert_eq!(b[*i], b':');
                *i += 1;
                v.push((k, value(b, i)));
            }
        }
        b'[' => {
            *i += 1;
            let mut v = Vec::new();
            loop {
                ws(b, i);
                if b[*i] == b']' {
                    *i += 1;
                    return J::Arr(v);
                }
                if b[*i] == b',' {
                    *i += 1;
                    continue;
                }
                v.push(value(b, i));
            }
        }
        b'"' => {
            *i += 1;
            let st = *i;
            while b[*i] != b'"' {
                if b[*i] == b'\\' {
                    *i += 1;
                }
                *i += 1;
            }
            let s = String::from_utf8(b[st..*i].to_vec()).unwrap();
            *i += 1;
            J::Str(s)
        }
        b't' => {
            *i += 4;
            J::Bool(true)
        }
        b'f' => {
            *i += 5;
            J::Bool(false)
        }
        b'n' => {
            *i += 4;
            J::Null
        }
        _ => {
            let st = *i;
            while *i < b.len() && !matches!(b[*i], b',' | b']' | b'}') && !(b[*i] as char).is_whitespace() {
                *i += 1;
            }
            J::Num(std::str::from_utf8(&b[st..*i]).unwrap().parse().unwrap())
        }
    }
}

pub fn load() -> J {
    parse(&crate::citypack::tables::read(&super::fixture("geom.json.gz")))
}

pub fn same_bits(a: f64, b: f64) -> bool {
    a.to_bits() == b.to_bits() || (a == 0.0 && b == 0.0)
}

pub fn ring_bits_eq(a: &[P], b: &[P]) -> bool {
    a.len() == b.len() && a.iter().zip(b).all(|(p, q)| same_bits(p.0, q.0) && same_bits(p.1, q.1))
}

/// Largest vertex distance of two rings of equal length (same start); infinity when the lengths differ.
pub fn ring_dev(a: &[P], b: &[P]) -> f64 {
    if a.len() != b.len() {
        return f64::INFINITY;
    }
    a.iter().zip(b).map(|(p, q)| ((p.0 - q.0).powi(2) + (p.1 - q.1).powi(2)).sqrt()).fold(0.0, f64::max)
}
