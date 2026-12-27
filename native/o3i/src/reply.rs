//! An answer: "O3IB", the length of the JSON (u32), the JSON with every array's type, shape and place, zeros to a
//! multiple of 8, the arrays. All numbers little-endian, places counted from the end of the zeros.
use std::fmt::Write;

pub trait Number: Copy {
    /// numpy's name of the type.
    const TYPE: &'static str;
    fn put(self, out: &mut Vec<u8>);
}
macro_rules! number {
    ($($t:ty, $name:literal);*) => {$(
        impl Number for $t {
            const TYPE: &'static str = $name;
            fn put(self, out: &mut Vec<u8>) {
                out.extend_from_slice(&self.to_le_bytes());
            }
        }
    )*};
}
number!(f64, "<f8"; f32, "<f4"; i32, "<i4"; u32, "<u4"; u16, "<u2"; u8, "|u1");

pub fn text(s: &str) -> String {
    let mut out = String::from('"');
    for c in s.chars() {
        match c {
            '"' | '\\' => out.extend(['\\', c]),
            c if c < ' ' => write!(out, "\\u{:04x}", c as u32).expect("string write"),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}
/// A finite number, as JSON writes it.
pub fn num(x: f64) -> String {
    if x.is_finite() {
        format!("{x:?}")
    } else {
        "null".to_owned()
    }
}
pub fn list(items: impl IntoIterator<Item = String>) -> String {
    format!("[{}]", items.into_iter().collect::<Vec<_>>().join(","))
}
pub fn dict(items: impl IntoIterator<Item = (String, String)>) -> String {
    let rows = items.into_iter().map(|(k, v)| format!("{}:{v}", text(&k)));
    format!("{{{}}}", rows.collect::<Vec<_>>().join(","))
}

#[derive(Default)]
pub struct Reply {
    head: Vec<(String, String)>,
    arrays: Vec<(String, String)>,
    body: Vec<u8>,
}

impl Reply {
    /// A value that is JSON already.
    pub fn json(&mut self, key: &str, value: String) {
        self.head.push((key.to_owned(), value));
    }

    /// Rows of `N` numbers; `N` = 0: single numbers.
    pub fn array<T: Number, const N: usize>(&mut self, key: &str, rows: impl IntoIterator<Item = [T; N]>) {
        self.body.resize(self.body.len().next_multiple_of(8), 0);
        let at = self.body.len();
        let mut n = 0;
        for row in rows {
            row.into_iter().for_each(|x| x.put(&mut self.body));
            n += 1;
        }
        self.entry::<T>(key, format!("[{n},{N}]"), at);
    }

    pub fn column<T: Number>(&mut self, key: &str, values: impl IntoIterator<Item = T>) {
        self.body.resize(self.body.len().next_multiple_of(8), 0);
        let at = self.body.len();
        let mut n = 0;
        for x in values {
            x.put(&mut self.body);
            n += 1;
        }
        self.entry::<T>(key, format!("[{n}]"), at);
    }

    fn entry<T: Number>(&mut self, key: &str, shape: String, at: usize) {
        self.arrays.push((key.to_owned(), format!("[{},{shape},{at}]", text(T::TYPE))));
    }

    pub fn bytes(mut self) -> Vec<u8> {
        self.head.push(("arrays".to_owned(), dict(self.arrays)));
        let json = dict(self.head);
        let mut out = b"O3IB".to_vec();
        (json.len() as u32).put(&mut out);
        out.extend_from_slice(json.as_bytes());
        out.resize(out.len().next_multiple_of(8), 0);
        out.extend_from_slice(&self.body);
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn places_are_multiples_of_eight() {
        let mut r = Reply::default();
        r.json("a\"\\\n", text("é\u{1}"));
        r.array("p", [[1u8, 2, 3]]);
        r.column("q", [1.5f64, f64::NAN]);
        r.array("none", [[0u32; 4]; 0]);
        let out = r.bytes();
        let n = u32::from_le_bytes(out[4..8].try_into().unwrap()) as usize;
        let json = std::str::from_utf8(&out[8..8 + n]).unwrap();
        assert_eq!(
            json,
            "{\"a\\\"\\\\\\u000a\":\"é\\u0001\",\"arrays\":{\"p\":[\"|u1\",[1,3],0],\"q\":[\"<f8\",[2],8],\
             \"none\":[\"<u4\",[0,4],24]}}"
        );
        let body = &out[(8 + n).next_multiple_of(8)..];
        assert_eq!(body[..8], [1, 2, 3, 0, 0, 0, 0, 0]);
        assert_eq!(body[8..16], 1.5f64.to_le_bytes());
        assert_eq!(body.len(), 24);
    }

    #[test]
    fn numbers_are_json() {
        assert_eq!([0.1, 1e30, -0.0, 5e-324, f64::NAN].map(num), ["0.1", "1e30", "-0.0", "5e-324", "null"]);
    }
}
