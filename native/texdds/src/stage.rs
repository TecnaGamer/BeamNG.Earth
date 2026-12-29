//! Prepare the DDS files in a private, writable mod staging directory.
//! The caller owns activation, old-file removal and optional pack downloads.
use crate::{encode_files, install, manifest, plan, stamp, TEXDDS_ID};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    fs,
    io::{self, Error, ErrorKind, Read},
    path::{Path, PathBuf},
};

mod prebuilt;

const STAMP: &str = ".bne_textures.json";
// Publish one small group at a time. All workers can encode independent
// strips even when one texture dominates the group.
const BATCH: usize = 4;
const MAX_JSON: u64 = 4 << 20;

#[derive(Debug, serde::Serialize)]
pub struct Summary {
    pub encoded: usize,
    pub reused: usize,
    pub fallbacks: Vec<String>,
}

fn invalid(message: impl Into<String>) -> Error {
    Error::new(ErrorKind::InvalidData, message.into())
}

fn json(path: &Path) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    match fs::File::open(path) {
        Ok(file) => file.take(MAX_JSON + 1).read_to_end(&mut data)?,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(e),
    };
    if data.is_empty() || data.len() as u64 > MAX_JSON {
        return Err(invalid(format!(
            "Invalid JSON file length at {}",
            path.display()
        )));
    }
    Ok(data)
}

// Only operate on ordinary files below roots provided by the installer.
// The staging directory is private to one installation for its lifetime.
pub(crate) fn check(path: &Path, dir: bool) -> io::Result<()> {
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            #[cfg(windows)]
            {
                use std::os::windows::fs::MetadataExt;
                if meta.file_attributes() & 0x400 != 0 {
                    return Err(invalid(format!("Reparse point at {}", path.display())));
                }
            }
            if if dir { meta.is_dir() } else { meta.is_file() } {
                Ok(())
            } else {
                Err(invalid(format!(
                    "Unexpected file type at {}",
                    path.display()
                )))
            }
        }
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
    }
}

fn checked(root: &Path, name: &str) -> io::Result<PathBuf> {
    let mut path = root.to_owned();
    let mut it = name.split('/').peekable();
    while let Some(part) = it.next() {
        path.push(part);
        check(&path, it.peek().is_some())?;
    }
    Ok(path)
}

fn as_text(path: &Path) -> io::Result<&str> {
    path.to_str()
        .ok_or_else(|| invalid("DDS encoder needs a UTF-8 path"))
}

struct Local<'a>(Vec<String>, &'a dyn Fn() -> io::Result<()>);
impl install::Encoder for Local<'_> {
    type Error = io::Error;
    fn encode(&mut self, jobs: Vec<install::Job>, threads: usize) -> io::Result<Vec<String>> {
        (self.1)()?;
        Ok(encode_files(&jobs, threads))
    }
    fn retry(&mut self, _: &str) -> io::Result<()> {
        Ok(())
    }
    fn switched(&mut self, name: &str) -> io::Result<()> {
        self.0.push(name.into());
        Ok(())
    }
}

/// Use the bundled manifest, frozen settings and any verified overrides.
/// The optional cache must be a trusted, local build cache. Reuse in the
/// staging directory additionally requires an exact file digest match.
pub fn prepare(
    sources: &Path,
    stage: &Path,
    cache: Option<&Path>,
    env: &HashMap<String, String>,
    overrides: HashMap<String, PathBuf>,
    threads: usize,
) -> io::Result<Summary> {
    let plan = inspect(sources, stage, cache, env, overrides)?;
    if plan.current {
        return Ok(Summary {
            encoded: 0,
            reused: plan.kept,
            fallbacks: vec![],
        });
    }
    plan.finish(stage, cache, threads, &|| Ok(()))
}

pub(crate) struct Plan {
    jobs: Vec<install::Texture>,
    kept: usize,
    ready: Option<prebuilt::Index>,
    pub current: bool,
}

/// The key `plan::build` gives an entry whose source has this digest.
fn content_key(entry: &plan::Entry, digest: &str) -> String {
    let mut key = Sha256::new();
    key.update(TEXDDS_ID);
    for field in [&entry.format[..], &entry.role, &entry.derive, digest] {
        key.update([0]);
        key.update(field);
    }
    format!("{:x}", key.finalize())
}

pub(crate) fn inspect(
    sources: &Path,
    stage: &Path,
    cache: Option<&Path>,
    env: &HashMap<String, String>,
    overrides: HashMap<String, PathBuf>,
) -> io::Result<Plan> {
    check(sources, true)?;
    check(stage, true)?;
    if let Some(path) = cache {
        check(path, true)?;
    }
    let stamp_file = checked(stage, STAMP)?;
    let data = json(&checked(sources, "textures.json")?)?;
    let mut entries = if data.is_empty() {
        Default::default()
    } else {
        manifest::select(&data, env)?
    };
    let mut input = Vec::with_capacity(entries.len());
    for (name, e) in &entries {
        checked(sources, &e.source)?;
        input.push(plan::Entry {
            name: name.clone(),
            source: e.source.clone(),
            format: e.format.clone(),
            role: e.role.clone(),
            derive: e.derive.clone(),
        });
    }
    let ready = prebuilt::load(sources, &data)?;
    let items = if let Some(index) = &ready {
        if !overrides.is_empty() {
            return Err(invalid("Prebuilt textures do not support source overrides"));
        }
        index.plan(sources, input)?
    } else {
        let mut buffer = vec![0; 128 * 1024];
        plan::build(sources, input, overrides, TEXDDS_ID, |path, fallback| {
            plan::digest(path, &mut buffer).map_err(|e| {
                Error::new(
                    e.kind(),
                    format!(
                        "{} texture {} could not be read ({e})",
                        if fallback { "Fallback" } else { "Selected" },
                        path.display()
                    ),
                )
            })
        })?
    };
    let prior = json(&stamp_file).ok().and_then(|b| {
        serde_json::from_slice::<serde_json::Map<String, serde_json::Value>>(&b).ok()
    });
    let mut files = install::Files::new();
    let mut jobs = Vec::with_capacity(items.len());
    let mut kept = 0;
    for item in items {
        let name = item.name;
        let dest = checked(stage, &name)?;
        as_text(&dest)?;
        let key = item.selected.key;
        let keep = prior
            .as_ref()
            .and_then(|s| s.get(&name))
            .and_then(|v| {
                if v.get("key")?.as_str()? != key {
                    return None;
                }
                let size = v.get("size")?.as_u64()?;
                let digest = v.get("sha256")?.as_str()?;
                if let Some(index) = &ready {
                    if !index.matches(&name, size, digest) {
                        return None;
                    }
                }
                Some(files.matches(&dest, size, digest))
            })
            .unwrap_or(false);
        kept += usize::from(keep);
        if !keep && ready.is_none() {
            if let Some(dir) = cache {
                checked(dir, &format!("{key}.dds"))?;
            }
        }
        let fallback = match item.fallback {
            Some(f) => {
                if let Some(dir) = cache {
                    checked(dir, &format!("{}.dds", f.key))?;
                }
                Some((as_text(&f.path)?.to_owned(), f.key))
            }
            None => None,
        };
        let e = entries
            .remove(&name)
            .expect("planner preserves the input keys");
        jobs.push(install::Texture {
            name,
            key,
            dest,
            source: as_text(&item.selected.path)?.to_owned(),
            format: e.format,
            role: e.role,
            derive: e.derive,
            keep,
            fallback,
        });
    }
    let current = kept == jobs.len() && prior.as_ref().is_some_and(|s| s.len() == kept);
    Ok(Plan {
        jobs,
        kept,
        ready,
        current,
    })
}

impl Plan {
    pub fn generated(&self) -> std::collections::HashSet<String> {
        self.jobs
            .iter()
            .map(|t| t.name.clone())
            .chain([STAMP.to_owned()])
            .collect()
    }

    // Keep the old tree readable throughout the build. Reused files are
    // immutable and all new DDS output is published by renaming a sibling.
    pub fn relocate(mut self, stage: &Path) -> io::Result<Self> {
        for t in &mut self.jobs {
            let dest = checked(stage, &t.name)?;
            as_text(&dest)?;
            if dest.try_exists()? {
                return Err(invalid(format!(
                    "Output already exists at {}",
                    dest.display()
                )));
            }
            if t.keep {
                fs::create_dir_all(dest.parent().unwrap())?;
                if fs::hard_link(&t.dest, &dest).is_err() {
                    let old = fs::metadata(&t.dest)?;
                    let mut source = fs::File::open(&t.dest)?;
                    let mut target = fs::File::create_new(&dest)?;
                    io::copy(&mut source, &mut target)?;
                    target.set_modified(old.modified()?)?;
                }
            }
            t.dest = dest;
        }
        Ok(self)
    }

    pub fn finish(
        self,
        stage: &Path,
        cache: Option<&Path>,
        threads: usize,
        check: &dyn Fn() -> io::Result<()>,
    ) -> io::Result<Summary> {
        let Self { jobs, kept, .. } = self;
        let stamp_file = checked(stage, STAMP)?;
        if let Some(index) = self.ready {
            return index.finish(jobs, &stamp_file, check);
        }
        let mut local = Local(vec![], check);
        let result = install::build(jobs, cache, BATCH, threads, &mut local)?;
        if !result.errors.is_empty() {
            return Err(invalid(result.errors.join("\n")));
        }
        fs::create_dir_all(stage)?;
        stamp::publish(
            &stamp_file,
            result
                .stamp
                .into_iter()
                .map(|s| stamp::Entry {
                    name: s.name,
                    key: s.key,
                    size: s.size,
                    digest: s.sha256,
                })
                .collect(),
        )?;
        Ok(Summary {
            encoded: result.encoded,
            reused: kept + result.cached,
            fallbacks: local.0,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn optional_failure_publishes_the_bundled_key_and_repairs_changed_files() {
        let dir = std::env::temp_dir().join(format!("dds-stage-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let dest = dir.join("mod");
        let optional = dir.join("bad.webp");
        fs::write(&optional, b"damaged").unwrap();
        fs::write(
            dir.join("textures.json"),
            br#"{"textures":{"art/test.dds":{"source":"a.png","format":"BC7","role":"data"}}}"#,
        )
        .unwrap();
        let mut png = png::Encoder::new(fs::File::create(dir.join("a.png")).unwrap(), 8, 8);
        png.set_color(png::ColorType::Rgb);
        png.write_header()
            .unwrap()
            .write_image_data(&[24; 192])
            .unwrap();
        let run = |overrides| prepare(&dir, &dest, None, &HashMap::new(), overrides, 1).unwrap();
        let built = run(HashMap::from([("a.png".into(), optional)]));
        assert_eq!(built.fallbacks, ["art/test.dds"]);
        let stamp = fs::read(dest.join(STAMP)).unwrap();
        assert_eq!(run(HashMap::new()).reused, 1);
        let dds = dest.join("art/test.dds");
        let original = fs::read(&dds).unwrap();
        fs::write(&dds, vec![0; original.len()]).unwrap();
        assert_eq!(run(HashMap::new()).encoded, 1);
        assert_eq!(fs::read(&dds).unwrap(), original);
        assert_eq!(fs::read(dest.join(STAMP)).unwrap(), stamp);
        fs::write(dir.join("a.png"), b"bad").unwrap();
        assert!(prepare(&dir, &dest, None, &HashMap::new(), HashMap::new(), 1).is_err());
        assert_eq!(fs::read(dest.join(STAMP)).unwrap(), stamp);
        fs::remove_dir_all(dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn linked_parent_cannot_redirect_generated_files() {
        let dir = std::env::temp_dir().join(format!("dds-symlink-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let stage = dir.join("mod");
        fs::create_dir(&stage).unwrap();
        std::os::unix::fs::symlink(&dir, stage.join("art")).unwrap();
        assert!(checked(&stage, "art/test.dds").is_err());
        fs::remove_dir_all(dir).unwrap();
    }
}
