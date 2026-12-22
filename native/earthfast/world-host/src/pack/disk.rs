//! Read the offline copy of the configured CDN namespace. Never scan
//! neighboring mirrors or fall through to a network or a local pack.
use super::{selection::read_pack, Pack, Pin};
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

impl Pack {
    pub fn cached(cache: &Path, base: &str, now: f64) -> Option<Self> {
        let cache = cache.canonicalize().ok()?;
        let root = cache
            .join(PACK_DIR)
            .join(namespace(base)?)
            .canonicalize()
            .ok()?;
        if !root.starts_with(&cache) {
            return None;
        }
        let index = read_pack(&root, INDEX_PATH, INDEX_MAX)?;
        let pin = Pin::choose(&index, now, |entry| {
            let file = format!(
                "{PACK_DIR}/{}/{}.json",
                entry.build,
                hex(&entry.manifest_sha256)
            );
            read_pack(&root, &file, entry.manifest_size as usize)
        })?;
        Some(Self {
            root,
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
