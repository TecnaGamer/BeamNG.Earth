//! Read the offline copy of the configured CDN namespace. Never scan
//! neighboring mirrors or fall through to a network or a local pack.
use super::{selection::read_pack, Pack, Pin, Session};
use crate::snowpack::{hex, sha256, ShardRef, INDEX_MAX, INDEX_PATH, PACK_DIR};
use std::path::Path;

fn namespace(base: &str) -> Option<String> {
    let base = base.trim_end_matches('/');
    let (scheme, rest) = base.split_once("://")?;
    if !scheme.eq_ignore_ascii_case("https") || rest.is_empty() || rest.starts_with('/') {
        return None;
    }
    Some(hex(&sha256(format!("{base}/{PACK_DIR}").as_bytes())))
}

// Python's pagesdata records embed a JSON string. Retain its field order
// and whitespace for byte-identical pin sets. Build IDs and digests have
// already been restricted to the v1 ASCII alphabet.
fn pin_text(pin: &Pin) -> String {
    let e = pin.entry();
    format!(
        r#"{{"format": "bsnp", "version": 1, "builds": [{{"build": "{}", "h0": "{}", "hours": {}, "manifest_size": {}, "manifest_sha256": "{}"}}]}}"#,
        e.build,
        &e.build[..10],
        e.hours,
        e.manifest_size,
        hex(&e.manifest_sha256)
    )
}

fn session_pin(
    session: &Session,
    ns: &str,
    decide: impl FnOnce() -> Option<Pin>,
    reopen: impl FnOnce(&[u8]) -> Option<Pin>,
) -> Option<Pin> {
    let mut selected = None;
    let text = session.take(ns, || {
        let pin = decide()?;
        let body = pin_text(&pin);
        selected = Some((body.clone(), pin));
        Some(body)
    })?;
    // A concurrent winner may have selected a different build. Reuse
    // the verified manifest only if its decision is identical.
    if let Some((mine, pin)) = selected {
        if mine == text {
            return Some(pin);
        }
    }
    reopen(text.as_bytes())
}

impl Pack {
    pub fn local_session(root: &Path, now: f64, session: Option<&Session>) -> Option<Self> {
        let root = root.canonicalize().ok()?;
        let pin = if let Some(session) = session {
            if !root.join("index.json").is_file() {
                return None;
            }
            let name = root.to_str()?;
            // Rust canonicalizes Windows drive paths to the extended-length
            // form. Python Path.resolve uses the normal drive spelling.
            #[cfg(windows)]
            let name = name.strip_prefix(r"\\?\").unwrap_or(name);
            let ns = hex(&sha256(name.as_bytes()));
            session_pin(
                session,
                &ns,
                || Pin::local(&root, now),
                |bytes| Pin::reopen_local(&root, bytes),
            )?
        } else {
            Pin::local(&root, now)?
        };
        Some(Self::from_pin(root, pin))
    }

    pub fn cached(cache: &Path, base: &str, now: f64) -> Option<Self> {
        Self::cached_session(cache, base, now, None)
    }

    pub fn cached_session(
        cache: &Path,
        base: &str,
        now: f64,
        session: Option<&Session>,
    ) -> Option<Self> {
        let ns = namespace(base)?;
        let cache = cache.canonicalize().ok()?;
        let root = cache
            .join(PACK_DIR)
            .join(&ns)
            .canonicalize()
            .ok()
            .filter(|root| root.starts_with(&cache));
        let manifest = |entry: &crate::snowpack::IndexEntry| {
            let file = format!(
                "{PACK_DIR}/{}/{}.json",
                entry.build,
                hex(&entry.manifest_sha256)
            );
            read_pack(root.as_deref()?, &file, entry.manifest_size as usize)
        };
        let decide = || {
            let index = read_pack(root.as_deref()?, INDEX_PATH, INDEX_MAX)?;
            Pin::choose(&index, now, manifest)
        };
        let pin = if let Some(session) = session {
            session_pin(session, &ns, decide, |bytes| Pin::reopen(bytes, manifest))?
        } else {
            decide()?
        };
        Some(Self {
            root: root?,
            pin,
            content_addressed: true,
            cache: Default::default(),
        })
    }

    pub(super) fn read_cached(&self, reference: &ShardRef) -> Option<Vec<u8>> {
        let file = format!(
            "{PACK_DIR}/{}/{}/{}-{}.bsp",
            self.pin.entry().build,
            reference.x,
            reference.y,
            hex(&reference.sha256)
        );
        read_pack(&self.root, &file, reference.size as usize)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::snowpack::{parse_index, sample_build};
    use std::fs;

    #[test]
    fn immutable_pins_reopen_the_same_inventory_or_stay_unavailable() {
        let tmp = std::env::temp_dir().join(format!(
            "earth-pin-inventory-{}-{}",
            std::process::id(),
            std::time::UNIX_EPOCH.elapsed().unwrap().as_nanos()
        ));
        fs::create_dir(&tmp).unwrap();
        let folder = tmp.join("pagesdata/session/shared");
        fs::create_dir_all(&folder).unwrap();
        let session = Session::open(&tmp, &folder).unwrap();
        let (shard, _, _, manifest, index) = sample_build(4, 1).unwrap();
        let now = f64::from(shard.h0) * 3600.;
        // No cached mirror at all is a real decision. Installing an index
        // later in this run cannot change the result for another process.
        assert!(Pack::cached_session(&tmp, BASE, now, Some(&session)).is_none());
        let entry = parse_index(&index).unwrap().remove(0);
        let root = tmp.join(PACK_DIR).join(namespace(BASE).unwrap());
        let build = root.join(&entry.build);
        fs::create_dir_all(&build).unwrap();
        fs::write(root.join("index.json"), index).unwrap();
        let file = build.join(format!("{}.json", hex(&entry.manifest_sha256)));
        fs::write(&file, &manifest).unwrap();
        let other = Session::open(&tmp, &folder).unwrap();
        assert!(Pack::cached_session(&tmp, BASE, now, Some(&other)).is_none());
        let fresh = tmp.join("pagesdata/session/fresh");
        fs::create_dir(&fresh).unwrap();
        let start = Session::open(&tmp, &fresh).unwrap();
        let first = Pack::cached_session(&tmp, BASE, now, Some(&start)).unwrap();
        assert_eq!(first.pin().entry(), &entry);
        let text = pin_text(first.pin());
        assert_eq!(parse_index(text.as_bytes()).unwrap(), vec![entry]);
        fs::remove_file(root.join("index.json")).unwrap();
        let later = Session::open(&tmp, &fresh).unwrap();
        let expired = now + 100. * 3600.;
        let same = Pack::cached_session(&tmp, BASE, expired, Some(&later)).unwrap();
        assert_eq!(same.pin().entry(), first.pin().entry());
        assert_eq!(same.pin().hour(expired), None);
        fs::write(&file, vec![b'x'; manifest.len()]).unwrap();
        assert!(Pack::cached_session(&tmp, BASE, now, Some(&later)).is_none());
        fs::remove_dir_all(tmp).unwrap();
    }
    const BASE: &str = "https://tiles.tgforever.net";

    #[test]
    fn namespaces_match_the_development_cache() {
        assert_eq!(
            namespace(BASE).unwrap(),
            "6674cc7ad9e166bb4f6db2d97174b02080df08e91195285d0a6ea5a992f71b33"
        );
        assert_eq!(namespace(BASE), namespace(&format!("{BASE}///")));
        assert_ne!(namespace(BASE), namespace(&format!("{BASE}/mirror")));
        for bad in [
            "",
            "file:///path",
            "http://example.com",
            "https://",
            "https:///x",
        ] {
            assert!(namespace(bad).is_none());
        }
    }

    #[test]
    fn cached_names_include_both_digests_and_never_guess_another_source() {
        let (shard, data, r, manifest, index) = sample_build(3, 1).unwrap();
        let entry = parse_index(&index).unwrap().remove(0);
        let tmp = std::env::temp_dir().join(format!(
            "earth-pack-cache-{}-{}",
            std::process::id(),
            std::time::UNIX_EPOCH.elapsed().unwrap().as_nanos()
        ));
        fs::create_dir(&tmp).unwrap();
        let root = tmp.join(PACK_DIR).join(namespace(BASE).unwrap());
        let build = root.join(&entry.build);
        let dir = build.join(r.x.to_string());
        fs::create_dir_all(&dir).unwrap();
        let now = f64::from(shard.h0) * 3600.;
        fs::write(root.join("index.json"), index).unwrap();
        fs::write(build.join("manifest.json"), &manifest).unwrap();
        assert!(Pack::cached(&tmp, BASE, now).is_none());
        fs::write(
            build.join(format!("{}.json", hex(&entry.manifest_sha256))),
            manifest,
        )
        .unwrap();
        fs::write(dir.join(format!("{}.bsp", r.y)), &data).unwrap();
        let key = (r.x, r.y);
        let missing = Pack::cached(&tmp, BASE, now).unwrap();
        assert!(missing.shard(key).is_none() && missing.cache().retryable(key));
        let path = dir.join(format!("{}-{}.bsp", r.y, hex(&r.sha256)));
        fs::write(&path, vec![0; data.len()]).unwrap();
        let bad = Pack::cached(&tmp, BASE, now).unwrap();
        assert!(bad.shard(key).is_none() && bad.cache().retryable(key));
        assert_eq!(fs::metadata(&path).unwrap().len(), r.size as u64);
        fs::write(path, data).unwrap();
        assert!(Pack::cached(&tmp, "https://other.invalid", now).is_none());
        let pack = Pack::cached(&tmp, BASE, now).unwrap();
        assert_eq!(*pack.shard(key).unwrap(), shard);
        fs::remove_dir_all(&tmp).unwrap();
    }
}
