//! Select a single immutable build for a session. Only parsed index entries
//! may reach the manifest reader. Verify the inventory before using any shard.
use crate::snowpack::{self, IndexEntry, Manifest, ShardRef};
use std::{
    fs::File,
    io::Read,
    path::{Component, Path},
};

const HOLD_HOURS: u32 = 24;

#[derive(Debug)]
pub struct Pin {
    entry: IndexEntry,
    manifest: Manifest,
}

fn utc_hour(now: f64) -> Option<u32> {
    (now.is_finite() && now >= 0.).then(|| (now / 3600.).floor() as u32)
}

fn elapsed(entry: &IndexEntry, utc: u32) -> Option<u32> {
    utc.checked_sub(entry.h0)
        .filter(|&h| h < u32::from(entry.hours) + HOLD_HOURS)
}

impl Pin {
    /// Prefer the newest active build, then the newest held build. A missing
    /// or damaged manifest only rules out that candidate.
    pub fn choose(
        index_bytes: &[u8],
        now: f64,
        mut get: impl FnMut(&IndexEntry) -> Option<Vec<u8>>,
    ) -> Option<Self> {
        let utc = utc_hour(now)?;
        let entries = snowpack::parse_index(index_bytes).ok()?;
        // parse_index requires strictly increasing start hours. Two passes
        // preserve that order within each group without sorting or copying.
        for held in [false, true] {
            for entry in entries.iter().rev() {
                let Some(h) = elapsed(entry, utc) else {
                    continue;
                };
                if (h >= u32::from(entry.hours)) != held {
                    continue;
                }
                if let Some(pin) = get(entry).and_then(|bytes| Self::verified(entry, &bytes)) {
                    return Some(pin);
                }
            }
        }
        None
    }

    fn verified(entry: &IndexEntry, bytes: &[u8]) -> Option<Self> {
        let manifest = snowpack::parse_manifest(bytes, entry).ok()?;
        Some(Self {
            entry: entry.clone(),
            manifest,
        })
    }

    pub fn entry(&self) -> &IndexEntry {
        &self.entry
    }

    /// A worker inherits the session decision as a one-entry v1 index.
    pub fn index_bytes(&self) -> Result<Vec<u8>, String> {
        snowpack::encode_index(std::slice::from_ref(&self.entry))
    }

    /// Verify the exact saved build without consulting a new index or clock.
    /// Expiry is checked when reading a replay hour.
    pub fn reopen(
        index_bytes: &[u8],
        get: impl FnOnce(&IndexEntry) -> Option<Vec<u8>>,
    ) -> Option<Self> {
        let entries = snowpack::parse_index(index_bytes).ok()?;
        let [entry] = entries.as_slice() else {
            return None;
        };
        Self::verified(entry, &get(entry)?)
    }

    pub fn hour(&self, now: f64) -> Option<usize> {
        let h = elapsed(&self.entry, utc_hour(now)?)?;
        Some(h.min(u32::from(self.entry.hours) - 1) as usize)
    }

    pub fn keys(&self) -> impl Iterator<Item = (u16, u16)> + '_ {
        self.manifest.shards.iter().map(|s| (s.x, s.y))
    }

    pub fn reference(&self, key: (u16, u16)) -> Option<&ShardRef> {
        let shards = &self.manifest.shards;
        let i = shards.binary_search_by_key(&key, |s| (s.x, s.y)).ok()?;
        Some(&shards[i])
    }

    /// A local pack root directly contains index.json.
    pub fn local(root: &Path, now: f64) -> Option<Self> {
        let bytes = read_pack(root, snowpack::INDEX_PATH, snowpack::INDEX_MAX)?;
        Self::choose(&bytes, now, |e| local_manifest(root, e))
    }

    pub fn reopen_local(root: &Path, index_bytes: &[u8]) -> Option<Self> {
        Self::reopen(index_bytes, |e| local_manifest(root, e))
    }

    /// Return the bounded compressed bytes. decode_shard verifies the digest
    /// and schema before replay. Reject references outside this inventory.
    pub fn read_local(&self, root: &Path, reference: &ShardRef) -> Option<Vec<u8>> {
        self.read_bounded(root, reference)
            .filter(|bytes| bytes.len() == reference.size as usize)
    }

    // Preserve short reads for the single integrity retry. Missing files,
    // policy violations and I/O failures go straight to the cooldown.
    pub(super) fn read_bounded(&self, root: &Path, reference: &ShardRef) -> Option<Vec<u8>> {
        let (x, y) = (reference.x, reference.y);
        if self.reference((x, y))? != reference {
            return None;
        }
        let name = snowpack::shard_path(&self.entry.build, x, y).ok()?;
        let size = reference.size as usize;
        read_pack(root, &name, size)
    }
}

fn local_manifest(root: &Path, entry: &IndexEntry) -> Option<Vec<u8>> {
    let name = snowpack::manifest_path(&entry.build).ok()?;
    read_pack(root, &name, entry.manifest_size as usize)
}

pub(super) fn read_pack(root: &Path, resource: &str, limit: usize) -> Option<Vec<u8>> {
    let rel = Path::new(resource).strip_prefix(snowpack::PACK_DIR).ok()?;
    if !rel.components().all(|c| matches!(c, Component::Normal(_))) {
        return None;
    }
    let root = root.canonicalize().ok()?;
    let path = root.join(rel).canonicalize().ok()?;
    if !path.starts_with(&root) {
        return None;
    }
    let meta = path.metadata().ok()?;
    if !meta.is_file() || meta.len() > limit as u64 {
        return None;
    }
    // Reject truncated files and growth during the read without ever
    // allocating more than the size checked above.
    let mut file = File::open(path).ok()?;
    let opened = file.metadata().ok()?;
    if !opened.is_file() || opened.len() != meta.len() {
        return None;
    }
    let mut bytes = vec![0; meta.len() as usize];
    file.read_exact(&mut bytes).ok()?;
    (file.read(&mut [0]).ok()? == 0).then_some(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn build(h0: u32, hours: u16) -> (IndexEntry, Vec<u8>) {
        let build = snowpack::id_for_inventory(h0, &[]);
        let manifest = snowpack::encode_manifest(&Manifest {
            build: build.clone(),
            h0,
            hours,
            code_ref: "test".into(),
            ..Manifest::default()
        })
        .unwrap();
        (
            IndexEntry {
                build,
                h0,
                hours,
                manifest_size: manifest.len() as u32,
                manifest_sha256: snowpack::sha256(&manifest),
            },
            manifest,
        )
    }

    #[test]
    fn active_before_held_then_newest_first() {
        let h = snowpack::SAMPLE_H0;
        let (a, ma) = build(h, 36);
        let (b, mb) = build(h + 6, 6);
        let (c, _) = build(h + 12, 24);
        let index = snowpack::encode_index(&[a.clone(), b.clone(), c]).unwrap();
        let now = f64::from(h + 15) * 3600.;
        let mut asked = Vec::new();
        let pin = Pin::choose(&index, now, |e| {
            asked.push(e.h0 - h);
            if e == &a {
                Some(ma.clone())
            } else {
                None
            }
        })
        .unwrap();
        assert_eq!(asked, [12, 0]);
        assert_eq!(pin.entry(), &a);
        asked.clear();
        let held = Pin::choose(&index, now, |e| {
            asked.push(e.h0 - h);
            Some(mb.clone()) // digest mismatch on both active candidates
        })
        .unwrap();
        assert_eq!(asked, [12, 0, 6]);
        assert_eq!(held.entry(), &b);
        assert_eq!(held.hour(now), Some(5));
        assert!(Pin::reopen(&index, |_| panic!("multi-entry pin")).is_none());
    }

    #[test]
    fn hour_boundaries_and_reopen() {
        let (e, bytes) = build(snowpack::SAMPLE_H0, 36);
        let start = f64::from(e.h0) * 3600.;
        let end = start + 60. * 3600.;
        let index = snowpack::encode_index(&[e]).unwrap();
        for utc in [start - 0.001, end, f64::NAN, f64::INFINITY, -1.] {
            assert!(Pin::choose(&index, utc, |_| panic!("ineligible")).is_none());
        }
        let p = Pin::choose(&index, start, |_| Some(bytes.clone())).unwrap();
        assert_eq!(p.hour(start - 0.001), None);
        assert_eq!(p.hour(start), Some(0));
        assert_eq!(p.hour(start + 3600.), Some(1));
        assert_eq!(p.hour(end - 0.001), Some(35));
        assert_eq!(p.hour(end), None);
        let saved = p.index_bytes().unwrap();
        assert_eq!(index, saved);
        assert!(Pin::reopen(&saved, |_| None).is_none());
        assert_eq!(
            Pin::reopen(&saved, |_| Some(bytes)).unwrap().entry(),
            p.entry()
        );
    }

    #[test]
    fn local_inventory_and_bounded_paths() {
        let (_, bytes, reference, manifest, index) = snowpack::sample_build(1, 1).unwrap();
        let entry = snowpack::parse_index(&index).unwrap().remove(0);
        let root = std::env::temp_dir().join(format!(
            "snowpack-selection-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        let dir = root.join(&entry.build);
        let folder = dir.join(reference.x.to_string());
        fs::create_dir_all(&folder).unwrap();
        fs::write(root.join("index.json"), &index).unwrap();
        fs::write(dir.join("manifest.json"), &manifest).unwrap();
        let shard = folder.join(format!("{}.bsp", reference.y));
        fs::write(&shard, &bytes).unwrap();
        let now = f64::from(entry.h0) * 3600.;
        let pin = Pin::local(&root, now).unwrap();
        assert_eq!(pin.reference((reference.x, reference.y)), Some(&reference));
        assert!(pin.reference((u16::MAX, 0)).is_none());
        assert_eq!(pin.read_local(&root, &reference).unwrap(), bytes);
        let mut foreign = reference;
        foreign.sha256[0] ^= 1;
        assert!(pin.read_local(&root, &foreign).is_none());
        fs::write(shard, &bytes[1..]).unwrap();
        assert!(pin.read_local(&root, &reference).is_none());
        fs::write(root.join("index.json"), vec![0; snowpack::INDEX_MAX + 1]).unwrap();
        assert!(Pin::local(&root, now).is_none());
        assert!(Pin::reopen_local(&root, &index).is_some());
        assert!(read_pack(&dir, "snowpack/v1/../index.json", snowpack::INDEX_MAX + 1).is_none());
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(root.join("index.json"), dir.join("link")).unwrap();
            assert!(read_pack(&dir, "snowpack/v1/link", snowpack::INDEX_MAX + 1).is_none());
        }
        fs::remove_file(dir.join("manifest.json")).unwrap();
        assert!(Pin::reopen_local(&root, &index).is_none());
        fs::remove_dir_all(root).unwrap();
    }
}
