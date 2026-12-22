//! Plan the non-generated part of a mod install without modifying either tree.
//! The caller owns the input trees and an empty, private staging directory.
use std::{
    collections::{HashMap, HashSet},
    fs::{self, File, FileTimes, Metadata},
    io::{self, Error, ErrorKind, Read},
    path::{Path, PathBuf},
};

const SKY_FLAG: &str = "lua/ge/extensions/beamngEarth/skypatch_flag.lua";
const STAMP: &str = ".bne_textures.json";

struct Entry {
    relative: PathBuf,
    size: u64,
    times: Option<FileTimes>,
}

pub(crate) struct Tree {
    source: PathBuf,
    folders: Vec<PathBuf>,
    files: Vec<Entry>,
    current: bool,
}

fn invalid(path: &Path) -> Error {
    Error::new(
        ErrorKind::InvalidData,
        format!("Unexpected mod entry at {}", path.display()),
    )
}

fn ordinary(path: &Path) -> io::Result<Metadata> {
    let meta = fs::symlink_metadata(path)?;
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return Err(invalid(path));
        }
    }
    if !meta.is_file() && !meta.is_dir() {
        return Err(invalid(path));
    }
    Ok(meta)
}

fn walk(
    root: &Path,
    source: bool,
    generated: &HashSet<String>,
    mut visit: impl FnMut(PathBuf, Metadata) -> io::Result<()>,
) -> io::Result<()> {
    if !ordinary(root)?.is_dir() {
        return Err(invalid(root));
    }
    let mut pending = vec![PathBuf::new()];
    while let Some(folder) = pending.pop() {
        for entry in fs::read_dir(root.join(&folder))? {
            let entry = entry?;
            let path = entry.path();
            let meta = ordinary(&path)?;
            let name = entry.file_name();
            if source
                && (name == "__pycache__"
                    || name == ".DS_Store"
                    || name.as_encoded_bytes().ends_with(b".pyc"))
            {
                continue;
            }
            let relative = folder.join(name);
            if meta.is_dir() {
                pending.push(relative.clone());
            } else {
                let key = relative.to_str().ok_or_else(|| invalid(&path))?;
                #[cfg(windows)]
                let normalized = key.replace('\\', "/");
                #[cfg(windows)]
                let key = normalized.as_str();
                if matches!(key, SKY_FLAG | STAMP) || generated.contains(key) {
                    continue;
                }
            }
            visit(relative, meta)?;
        }
    }
    Ok(())
}

fn same(a: &Path, b: &Path, mut size: u64, buf: &mut [u8]) -> io::Result<bool> {
    let (left, right) = buf.split_at_mut(buf.len() / 2);
    let (mut a, mut b) = (File::open(a)?, File::open(b)?);
    while size != 0 {
        let n = size.min(left.len() as u64) as usize;
        a.read_exact(&mut left[..n])?;
        b.read_exact(&mut right[..n])?;
        if left[..n] != right[..n] {
            return Ok(false);
        }
        size -= n as u64;
    }
    Ok(a.read(&mut left[..1])? == 0 && b.read(&mut right[..1])? == 0)
}

fn times(meta: &Metadata) -> io::Result<FileTimes> {
    Ok(FileTimes::new()
        .set_accessed(meta.accessed()?)
        .set_modified(meta.modified()?))
}

pub(crate) fn plan(
    source: &Path,
    old: Option<&Path>,
    generated: &HashSet<String>,
) -> io::Result<Tree> {
    let mut installed = HashMap::new();
    if let Some(root) = old {
        walk(root, false, generated, |relative, meta| {
            if meta.is_file() {
                installed.insert(relative, meta);
            }
            Ok(())
        })?;
    }
    let mut tree = Tree {
        source: source.to_owned(),
        folders: Vec::new(),
        files: Vec::new(),
        current: old.is_some(),
    };
    let mut buf = vec![0u8; 128 * 1024];
    walk(source, true, generated, |relative, meta| {
        if meta.is_dir() {
            tree.folders.push(relative);
            return Ok(());
        }
        let size = meta.len();
        // Keep the old material time only when its entire content is identical.
        // A false match leaves BeamNG using an outdated terrain material cache.
        let times = match old {
            None => Some(times(&meta)?),
            Some(root) => match installed.remove(&relative) {
                Some(previous)
                    if previous.len() == size
                        && same(
                            &source.join(&relative),
                            &root.join(&relative),
                            size,
                            &mut buf,
                        )? =>
                {
                    Some(times(&previous)?)
                }
                _ => None,
            },
        };
        tree.current &= times.is_some();
        tree.files.push(Entry {
            relative,
            size,
            times,
        });
        Ok(())
    })?;
    tree.current &= installed.is_empty();
    Ok(tree)
}

impl Tree {
    pub(crate) fn current(&self) -> bool {
        self.current
    }

    pub(crate) fn copy(&self, stage: &Path) -> io::Result<()> {
        if !ordinary(stage)?.is_dir() || fs::read_dir(stage)?.next().transpose()?.is_some() {
            return Err(invalid(stage));
        }
        for relative in &self.folders {
            fs::create_dir(stage.join(relative))?;
        }
        for entry in &self.files {
            let source = self.source.join(&entry.relative);
            let meta = ordinary(&source)?;
            if !meta.is_file() || meta.len() != entry.size {
                return Err(invalid(&source));
            }
            let mut input = File::open(&source)?;
            let mut dest = File::create_new(stage.join(&entry.relative))?;
            if io::copy(&mut input, &mut dest)? != entry.size {
                return Err(invalid(&source));
            }
            if let Some(times) = entry.times {
                dest.set_times(times)?;
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, SystemTime};

    fn folder(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("earth-tree-{}-{label}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        dir
    }

    fn write(path: &Path, bytes: &[u8], seconds: u64) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, bytes).unwrap();
        File::options()
            .write(true)
            .open(path)
            .unwrap()
            .set_modified(SystemTime::UNIX_EPOCH + Duration::from_secs(seconds))
            .unwrap();
    }

    #[test]
    fn fresh_update_and_recheck_preserve_only_valid_times() {
        let root = folder("times");
        let (src, old, stage) = (root.join("src"), root.join("old"), root.join("stage"));
        fs::create_dir(&old).unwrap();
        fs::create_dir(&stage).unwrap();
        let generated = HashSet::from(["art/diffuse.dds".into()]);
        let modified = |name: &Path| fs::metadata(name).unwrap().modified().unwrap();
        let mut bytes = vec![9; 65537];
        write(&src.join("art/a"), &bytes, 12000);
        write(&src.join("art/b"), b"same", 12000);
        for name in ["temp.pyc", "art/.DS_Store", "__pycache__/test"] {
            write(&src.join(name), b"ignored", 12000);
        }
        let fresh = plan(&src, None, &generated).unwrap();
        assert!(!fresh.current());
        fresh.copy(&old).unwrap();
        assert_eq!(modified(&old.join("art/a")), modified(&src.join("art/a")));
        assert!(!old.join("temp.pyc").exists());
        assert!(!old.join("art/.DS_Store").exists());
        assert!(!old.join("__pycache__").exists());
        for name in [SKY_FLAG, STAMP, "art/diffuse.dds"] {
            write(&old.join(name), b"generated", 12000);
        }
        let check = || plan(&src, Some(&old), &generated).unwrap();
        assert!(check().current());
        write(&old.join("extra"), b"", 12000);
        assert!(!check().current());
        fs::remove_file(old.join("extra")).unwrap();
        bytes[65536] = 10;
        write(&src.join("art/a"), &bytes, 12000);
        write(&src.join("art/b"), b"same", 24000);
        let update = check();
        assert!(!update.current());
        update.copy(&stage).unwrap();
        assert_eq!(fs::read(stage.join("art/a")).unwrap(), bytes);
        assert!(modified(&stage.join("art/a")) > modified(&src.join("art/a")));
        assert_eq!(modified(&stage.join("art/b")), modified(&old.join("art/b")));
        assert!(!stage.join(SKY_FLAG).exists());
        assert!(update.copy(&old).is_err());
        assert!(plan(&src, Some(&stage), &generated).unwrap().current());
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn rejects_linked_files_roots_and_nonfiles() {
        use std::os::unix::fs::symlink;
        let root = folder("links");
        let src = root.join("source");
        fs::create_dir(&src).unwrap();
        symlink(&src, root.join("link")).unwrap();
        assert!(plan(&root.join("link"), None, &HashSet::new()).is_err());
        symlink(root.join("link"), src.join(STAMP)).unwrap();
        assert!(plan(&src, None, &HashSet::new()).is_err());
        fs::remove_file(src.join(STAMP)).unwrap();
        assert!(ordinary(Path::new("/dev/null")).is_err());
        fs::remove_dir_all(root).unwrap();
    }
}
