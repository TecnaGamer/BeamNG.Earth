use serde::{
    de::{MapAccess, Visitor},
    Deserialize, Deserializer, Serialize, Serializer,
};
use std::{
    collections::HashMap,
    fmt::{self, Write},
    io,
};

// JSON object order matters here, including the position of a replaced
// grant. serde_json::Value's usual sorted map would rewrite unrelated keys.
#[derive(Default)]
pub(super) struct Fields(pub(super) Vec<(String, Item)>);

#[derive(Deserialize, Serialize)]
#[serde(untagged)]
pub(super) enum Item {
    Object(Fields),
    Array(Vec<Item>),
    Scalar(serde_json::Value),
}

impl<'de> Deserialize<'de> for Fields {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Object;
        impl<'de> Visitor<'de> for Object {
            type Value = Fields;

            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("an object")
            }

            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Fields, M::Error> {
                let mut entries = Vec::<(String, Item)>::new();
                let mut index = HashMap::<String, usize>::new();
                while let Some((key, value)) = map.next_entry::<String, Item>()? {
                    if let Some(&i) = index.get(&key) {
                        entries[i].1 = value;
                    } else {
                        index.insert(key.clone(), entries.len());
                        entries.push((key, value));
                    }
                }
                Ok(Fields(entries))
            }
        }
        d.deserialize_map(Object)
    }
}

impl Serialize for Fields {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_map(self.0.iter().map(|(k, v)| (k, v)))
    }
}

impl Fields {
    pub(super) fn take(&mut self, name: &str) -> Self {
        match self.0.iter_mut().find(|(k, _)| k == name) {
            Some((_, Item::Object(o))) => std::mem::take(o),
            _ => Self::default(),
        }
    }

    pub(super) fn insert(&mut self, key: &str, value: Item) {
        if let Some((_, old)) = self.0.iter_mut().find(|(k, _)| k == key) {
            *old = value;
        } else {
            self.0.push((key.into(), value));
        }
    }
}

impl Fields {
    pub(super) fn document(&self) -> io::Result<String> {
        // Match indent=2 and ensure_ascii, including DEL and surrogate pairs.
        let json = serde_json::to_string_pretty(self)?;
        if json.bytes().all(|c| c < 127) {
            return Ok(json);
        }
        let mut ascii = String::with_capacity(json.len());
        for u in json.encode_utf16() {
            if u < 127 {
                ascii.push(u as u8 as char);
            } else {
                write!(ascii, "\\u{u:04x}").unwrap();
            }
        }
        Ok(ascii)
    }
}
