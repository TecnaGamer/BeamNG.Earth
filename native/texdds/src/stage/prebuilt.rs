//! Offline bundles may replace source images with content-keyed DDS files.
//! Trust the bundle like the source mod, never the mutable install stamp.
use super::{checked, install, invalid, json, plan, stamp, Summary, TEXDDS_ID};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    fs::{self, File},
    io::{self, Read, Write},
    path::Path,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Index {
    version: u32,
    encoder: String,
    manifest_sha256: String,
    textures: HashMap<String, Record>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    key: String,
    size: u64,
    sha256: String,
    source_sha256: String,
}

fn digest(text: &str) -> bool {
    text.len() == 64
        && text
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

pub(super) fn load(root: &Path, manifest: &[u8]) -> io::Result<Option<Index>> {
    let bytes = json(&checked(root, "prebuilt.json")?)?;
    if bytes.is_empty() {
        return Ok(None);
    }
    let index: Index = serde_json::from_slice(&bytes).map_err(|e| invalid(e.to_string()))?;
    if manifest.is_empty()
        || index.version != 1
        || index.encoder != TEXDDS_ID
        || index.manifest_sha256 != format!("{:x}", Sha256::digest(manifest))
    {
        return Err(invalid("Prebuilt texture manifest or encoder mismatch"));
    }
    Ok(Some(index))
}

impl Index {
    pub(super) fn plan(&self, root: &Path, input: Vec<plan::Entry>) -> io::Result<Vec<plan::Item>> {
        input
            .into_iter()
            .map(|entry| {
                let row = self
                    .textures
                    .get(&entry.name)
                    .ok_or_else(|| invalid(format!("Missing prebuilt texture {}", entry.name)))?;
                let key = plan::content_key(TEXDDS_ID, &entry, &row.source_sha256);
                if key != row.key
                    || !digest(&row.source_sha256)
                    || !digest(&row.sha256)
                    || !(148..=64 * 1024 * 1024).contains(&row.size)
                {
                    return Err(invalid(format!("Invalid prebuilt texture {}", entry.name)));
                }
                let path = checked(root, &format!("ready/{key}.dds"))?;
                Ok(plan::Item {
                    name: entry.name,
                    selected: plan::FileKey { path, key },
                    fallback: None,
                })
            })
            .collect()
    }

    pub(super) fn matches(&self, name: &str, size: u64, digest: &str) -> bool {
        let row = &self.textures[name];
        row.size == size && row.sha256 == digest
    }

    pub(super) fn finish(
        self,
        jobs: Vec<install::Texture>,
        stamp_file: &Path,
        check: &dyn Fn() -> io::Result<()>,
    ) -> io::Result<Summary> {
        let mut buffer = vec![0; 128 * 1024];
        let reused = jobs.len();
        let mut records = Vec::with_capacity(reused);
        for job in jobs {
            check()?;
            let row = &self.textures[&job.name];
            if !job.keep {
                let mut src = File::open(&job.source)?;
                if src.metadata()?.len() != row.size {
                    return Err(invalid(format!("Wrong DDS length for {}", job.name)));
                }
                crate::texture_output::publish(&job.dest, |mut dst| {
                    let mut hash = Sha256::new();
                    let mut left = row.size;
                    while left > 0 {
                        check()?;
                        let n = left.min(buffer.len() as u64) as usize;
                        let bytes = &mut buffer[..n];
                        src.read_exact(bytes)?;
                        if left == row.size && !bytes.starts_with(b"DDS ") {
                            return Err(invalid(format!("Invalid DDS for {}", job.name)));
                        }
                        hash.update(&*bytes);
                        dst.write_all(bytes)?;
                        left -= n as u64;
                    }
                    if format!("{:x}", hash.finalize()) != row.sha256 {
                        return Err(invalid(format!("DDS digest mismatch for {}", job.name)));
                    }
                    check()
                })?;
            }
            records.push(stamp::Entry {
                name: job.name,
                key: job.key,
                size: row.size,
                digest: row.sha256.clone(),
            });
        }
        check()?;
        fs::create_dir_all(stamp_file.parent().unwrap())?;
        stamp::publish(stamp_file, records)?;
        Ok(Summary {
            encoded: 0,
            reused,
            fallbacks: vec![],
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::stage::{inspect, prepare, STAMP};
    use serde_json::json;
    use std::cell::Cell;

    #[test]
    fn prebuilt_checks_bytes_before_publish_and_repairs_a_forged_stamp() {
        let root = std::env::temp_dir().join(format!("dds-ready-{}", std::process::id()));
        let stage = root.join("stage");
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("ready")).unwrap();
        let manifest =
            br#"{"textures":{"art/cliff/a.dds":{"source":"a.webp","format":"BC7","role":"data"}}}"#;
        fs::write(root.join("textures.json"), manifest).unwrap();
        let sha = |bytes: &[u8]| format!("{:x}", Sha256::digest(bytes));
        let source = sha(b"source");
        let key = sha([TEXDDS_ID, "BC7", "data", "", &source]
            .join("\0")
            .as_bytes());
        let mut data = vec![0; 150000];
        data[..4].copy_from_slice(b"DDS ");
        let index = root.join("prebuilt.json");
        let mut info = json!({"version":1,"encoder":TEXDDS_ID,"manifest_sha256":sha(manifest),
          "textures":{"art/cliff/a.dds":{"key":key,"source_sha256":source,"size":data.len(),"sha256":sha(&data)}}});
        fs::write(&index, info.to_string()).unwrap();
        let env = HashMap::from([("BNE_CLIFFS".into(), "on".into())]);
        let run =
            |env: &HashMap<String, String>| prepare(&root, &stage, None, env, HashMap::new(), 1);
        assert_eq!(run(&HashMap::new()).unwrap().reused, 0);
        assert!(run(&env).is_err());
        let blob = root.join(format!("ready/{key}.dds"));
        let dest = stage.join("art/cliff/a.dds");
        fs::write(&blob, &data).unwrap();
        let built = run(&env).unwrap();
        assert_eq!((built.encoded, built.reused), (0, 1));
        let stamp = stage.join(STAMP);
        let valid = fs::read(&stamp).unwrap();
        let mut damaged = data.clone();
        damaged[140000] = 7;
        fs::write(&dest, &damaged).unwrap();
        let forged = String::from_utf8(valid.clone())
            .unwrap()
            .replace(&sha(&data), &sha(&damaged));
        fs::write(&stamp, &forged).unwrap();
        fs::write(&blob, &damaged).unwrap();
        assert!(run(&env).is_err());
        assert_eq!(fs::read_to_string(&stamp).unwrap(), forged);
        fs::write(&blob, &data).unwrap();
        let plan = inspect(&root, &stage, None, &env, HashMap::new()).unwrap();
        let calls = Cell::new(0);
        assert!(plan
            .finish(&stage, None, 1, &|| {
                calls.set(calls.get() + 1);
                if calls.get() == 3 {
                    return Err(io::Error::other("cancel"));
                }
                Ok(())
            })
            .is_err());
        assert_eq!(fs::read(&dest).unwrap(), damaged);
        assert_eq!(fs::read_dir(dest.parent().unwrap()).unwrap().count(), 1);
        run(&env).unwrap();
        assert_eq!(fs::read(&dest).unwrap(), data);
        assert_eq!(fs::read(&stamp).unwrap(), valid);
        fs::remove_file(blob).unwrap();
        assert!(
            inspect(&root, &stage, None, &env, HashMap::new())
                .unwrap()
                .current
        );
        assert!(inspect(
            &root,
            &stage,
            None,
            &env,
            HashMap::from([("a.webp".into(), dest)])
        )
        .is_err());
        info["textures"]["art/cliff/a.dds"]["key"] = json!("../bad");
        fs::write(index, info.to_string()).unwrap();
        assert!(run(&env).is_err());
        fs::write(root.join("textures.json"), br#"{"textures":{}}"#).unwrap();
        assert!(run(&env).is_err());
        fs::remove_dir_all(root).unwrap();
    }
}
