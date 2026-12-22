//! One bounded digest buffer per plan. The index is never iterated: plan
//! order and the first missing source follow the sorted DDS paths.
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    fs::File,
    io::{self, Read},
    path::{Path, PathBuf},
};

pub struct Entry {
    pub name: String,
    pub source: String,
    pub format: String,
    pub role: String,
    pub derive: String,
}
pub struct FileKey {
    pub path: PathBuf,
    pub key: String,
}
pub struct Item {
    pub name: String,
    pub selected: FileKey,
    pub fallback: Option<FileKey>,
}
#[derive(Debug)]
pub struct Missing {
    pub path: PathBuf,
    pub error: io::Error,
    pub fallback: bool,
}

fn digest(path: &Path, buffer: &mut [u8]) -> io::Result<String> {
    let mut file = File::open(path)?;
    let mut hash = Sha256::new();
    loop {
        match file.read(buffer) {
            Ok(0) => return Ok(format!("{:x}", hash.finalize())),
            Ok(n) => hash.update(&buffer[..n]),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
}

pub(crate) fn content_key(encoder: &str, entry: &Entry, digest: &str) -> String {
    let mut key = Sha256::new();
    key.update(encoder.as_bytes());
    for field in [&entry.format[..], &entry.role, &entry.derive, digest] {
        key.update([0]);
        key.update(field.as_bytes());
    }
    format!("{:x}", key.finalize())
}

pub fn plan(
    root: &Path,
    entries: Vec<Entry>,
    overrides: HashMap<String, PathBuf>,
    encoder: &str,
) -> Result<Vec<Item>, Missing> {
    let mut buf = vec![0; 128 * 1024];
    build(root, entries, overrides, encoder, |path| {
        digest(path, &mut buf)
    })
}

fn build(
    root: &Path,
    mut entries: Vec<Entry>,
    overrides: HashMap<String, PathBuf>,
    encoder: &str,
    mut hash: impl FnMut(&Path) -> io::Result<String>,
) -> Result<Vec<Item>, Missing> {
    entries.sort_unstable_by(|a, b| a.name.cmp(&b.name));
    let mut hashes = HashMap::new();
    let mut out = Vec::with_capacity(entries.len());
    for e in entries {
        let mut resolve = |path: PathBuf, fallback: bool| -> Result<FileKey, Missing> {
            let digest = match hashes.entry(path.clone()) {
                std::collections::hash_map::Entry::Occupied(item) => item.into_mut(),
                std::collections::hash_map::Entry::Vacant(item) => {
                    let value = hash(&path).map_err(|error| Missing {
                        path: path.clone(),
                        error,
                        fallback,
                    })?;
                    item.insert(value)
                }
            };
            Ok(FileKey {
                path,
                key: content_key(encoder, &e, digest),
            })
        };
        let bundled = root.join(e.source.split('/').collect::<PathBuf>());
        let optional = overrides.get(&e.source);
        let source = optional
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(&bundled);
        let selected = resolve(source.clone(), false)?;
        let fallback = optional.map(|_| resolve(bundled, true)).transpose()?;
        out.push(Item {
            name: e.name,
            selected,
            fallback,
        });
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn entry(name: &str) -> Entry {
        Entry {
            name: name.into(),
            source: "colour.webp".into(),
            format: "BC4".into(),
            role: "data".into(),
            derive: name.into(),
        }
    }
    #[test]
    fn shared_maps_read_both_sources_once() {
        let mut calls = Vec::new();
        let alt = HashMap::from([("colour.webp".into(), "pack.webp".into())]);
        let items = build(
            Path::new("bundle"),
            vec![entry("b"), entry("a")],
            alt,
            "enc",
            |p| {
                calls.push(p.to_owned());
                Ok(calls.len().to_string())
            },
        )
        .unwrap();
        assert_eq!(
            calls,
            [
                PathBuf::from("pack.webp"),
                Path::new("bundle").join("colour.webp")
            ]
        );
        assert_eq!(items[0].name, "a");
        assert_ne!(items[0].selected.key, items[1].selected.key);
        assert_eq!(
            items[0].selected.key,
            format!("{:x}", Sha256::digest(b"enc\0BC4\0data\0a\x001"))
        );
        assert_eq!(
            items[0].fallback.as_ref().unwrap().key,
            format!("{:x}", Sha256::digest(b"enc\0BC4\0data\0a\x002"))
        );
    }
}
