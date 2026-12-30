//! The decoded elevation mirror (<cache>/decoded) cut back to its size, the
//! least recently written tiles first. It deletes files: everything it may
//! remove was found by its own walk below that folder, links to folders are
//! never entered, and a link to a file is removed itself, not its target.
use std::{
    fs, io,
    path::{self, Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

/// Python's st_mtime: whole seconds rounded down, plus the nanoseconds.
fn seconds(time: SystemTime) -> f64 {
    let (whole, nanos) = match time.duration_since(UNIX_EPOCH) {
        Ok(d) => (d.as_secs() as f64, d.subsec_nanos()),
        Err(e) => match (e.duration().as_secs() as f64, e.duration().subsec_nanos()) {
            (s, 0) => (-s, 0),
            (s, n) => (-s - 1., 1_000_000_000 - n),
        },
    };
    whole + 1e-9 * f64::from(nanos)
}

struct Entry {
    time: f64,
    bytes: u64,
    path: PathBuf,
}

/// Remove the oldest entries of a mirror above mb until 80 % of it is left.
/// One that cannot be removed still counts, and the next is tried.
fn trim(entries: &mut [Entry], mb: f64, mut remove: impl FnMut(&Path) -> bool) {
    let mut total: u128 = entries.iter().map(|f| u128::from(f.bytes)).sum();
    if total as f64 <= mb * 1e6 {
        return;
    }
    // Python's sorted((st_mtime, st_size, path)). The paths as text: Path's
    // own order goes by component ("a/b" before "a-b/c", the text after it).
    entries.sort_unstable_by(|a, b| {
        let (x, y) = (a.path.as_os_str(), b.path.as_os_str());
        a.time
            .total_cmp(&b.time)
            .then_with(|| a.bytes.cmp(&b.bytes))
            .then_with(|| x.as_encoded_bytes().cmp(y.as_encoded_bytes()))
    });
    for entry in entries {
        if remove(&entry.path) {
            total -= u128::from(entry.bytes);
            if total as f64 <= 0.8 * mb * 1e6 {
                break;
            }
        }
    }
}

/// The tiles below root, as os.walk and os.stat find them: root itself may be
/// a link (a mirror moved to another drive), linked folders inside it are not
/// entered. A folder that cannot be read whole is left out.
fn tiles(root: &Path) -> Vec<Entry> {
    let mut folders = vec![root.to_path_buf()];
    let mut entries = Vec::new();
    while let Some(folder) = folders.pop() {
        let children = fs::read_dir(folder).and_then(|d| d.collect::<io::Result<Vec<_>>>());
        for child in children.unwrap_or_default() {
            let path = child.path();
            if child.file_type().is_ok_and(|kind| kind.is_dir()) {
                folders.push(path);
                continue;
            }
            let name = child.file_name();
            let name = name.as_encoded_bytes();
            if !name.ends_with(b".npy") && !name.ends_with(b".f32z") {
                continue;
            }
            let Ok(info) = fs::metadata(&path) else {
                continue;
            };
            let Ok(time) = info.modified() else { continue };
            if !info.is_dir() {
                entries.push(Entry {
                    time: seconds(time),
                    bytes: info.len(),
                    path,
                });
            }
        }
    }
    entries
}

/// Remove a found tile. Every folder between root and it is looked at again:
/// one replaced by a link since the walk would lead outside the mirror.
fn remove_below(root: &Path, file: &Path) -> bool {
    file.starts_with(root)
        && file
            .ancestors()
            .skip(1)
            .take_while(|folder| *folder != root)
            .all(|folder| fs::symlink_metadata(folder).is_ok_and(|m| m.is_dir()))
        && fs::remove_file(file).is_ok()
}

pub fn prune(cache: &Path, mb: f64) {
    if cache.as_os_str().is_empty() || !mb.is_finite() || mb < 0. {
        return;
    }
    // A relative cache folder stays the one of the call.
    let Ok(root) = path::absolute(cache.join("decoded")) else {
        return;
    };
    trim(&mut tiles(&root), mb, |file| remove_below(&root, file));
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    struct Scratch(PathBuf);

    impl Scratch {
        fn new(name: &str) -> Self {
            let root =
                std::env::temp_dir().join(format!("demmirror-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            fs::create_dir_all(root.join("cache/decoded/v1")).unwrap();
            Self(root)
        }

        fn file(&self, name: &str) -> PathBuf {
            let path = self.0.join(name);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, b"xyz").unwrap();
            path
        }

        fn prune(&self, mb: f64) {
            prune(&self.0.join("cache"), mb);
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn times_as_python_reads_them() {
        let at = |s, n| UNIX_EPOCH + Duration::new(s, n);
        assert_eq!(seconds(at(1000, 0)), 1000.);
        assert_eq!(
            seconds(at(1_767_000_000, 123_456_789)),
            1_767_000_000. + 1e-9 * 123_456_789.
        );
        assert_eq!(seconds(UNIX_EPOCH - Duration::new(3, 0)), -3.);
        assert_eq!(
            seconds(UNIX_EPOCH - Duration::from_millis(250)),
            -1. + 1e-9 * 750_000_000.
        );
    }

    #[test]
    fn ties_are_ordered_and_failed_removals_do_not_count() {
        let mut entries = [
            (2., 3, "z"),
            (1., 4, "a"),
            (1., 3, "c"),
            (1., 3, "b/x"),
            (1., 3, "b-1/x"),
        ]
        .map(|(time, bytes, name)| Entry {
            time,
            bytes,
            path: PathBuf::from(name),
        });
        trim(&mut entries, 16. / 1e6, |_| panic!("at budget"));
        let mut names = Vec::new();
        trim(&mut entries, 13. / 1e6, |p| {
            names.push(p.to_owned());
            p != Path::new("b/x")
        });
        assert_eq!(names, ["b-1/x", "b/x", "c"].map(PathBuf::from));
    }

    #[test]
    fn only_tiles_below_decoded() {
        let s = Scratch::new("tiles");
        let kept = [
            "cache/a.npy",
            "cache/raw/a.f32z",
            "cache/decoded.npy",
            "cache/decoded/v1/c.npy.claim",
            "cache/decoded/v1/d.f32z.1.2.tmp",
            "cache/decoded/v1/e.NPY",
        ]
        .map(|n| s.file(n));
        let gone = ["cache/decoded/a.npy", "cache/decoded/v1/2/b.f32z"].map(|n| s.file(n));
        fs::create_dir(s.0.join("cache/decoded/v1/folder.npy")).unwrap();
        s.prune(f64::NAN);
        s.prune(-1.);
        s.prune(f64::INFINITY);
        prune(Path::new(""), 0.);
        prune(&s.0.join("missing"), 0.);
        prune(&s.0.join("cache/a.npy"), 0.);
        assert!(gone.iter().all(|p| p.exists()));
        s.prune(0.);
        assert!(kept.iter().all(|p| p.exists()));
        assert!(!gone.iter().any(|p| p.exists()));
        assert!(s.0.join("cache/decoded/v1/folder.npy").is_dir());
    }

    #[cfg(unix)]
    #[test]
    fn links_never_lead_outside() {
        use std::os::unix::fs::symlink;
        let s = Scratch::new("links");
        let outside = [s.file("outside/a.npy"), s.file("outside/b.f32z")];
        let v1 = s.0.join("cache/decoded/v1");
        symlink(s.0.join("outside"), v1.join("folder")).unwrap();
        symlink(s.0.join("outside"), v1.join("folder.npy")).unwrap();
        symlink(&v1, v1.join("loop")).unwrap();
        symlink(&outside[0], v1.join("file.npy")).unwrap();
        symlink("nowhere", v1.join("broken.npy")).unwrap();
        s.prune(0.);
        assert!(outside.iter().all(|p| p.exists()));
        // The link itself went, as with os.remove.
        assert!(fs::symlink_metadata(v1.join("file.npy")).is_err());
        assert!(fs::symlink_metadata(v1.join("folder.npy")).is_ok());
        assert!(fs::symlink_metadata(v1.join("broken.npy")).is_ok());
    }

    #[cfg(unix)]
    #[test]
    fn a_linked_top_folder_is_followed() {
        let s = Scratch::new("top");
        fs::remove_dir_all(s.0.join("cache/decoded")).unwrap();
        let tile = s.file("drive/v1/a.f32z");
        let beside = s.file("beside.f32z");
        std::os::unix::fs::symlink(s.0.join("drive"), s.0.join("cache/decoded")).unwrap();
        s.prune(0.);
        assert!(!tile.exists());
        assert!(beside.exists());
    }

    #[cfg(unix)]
    #[test]
    fn a_folder_or_file_replaced_after_the_walk() {
        let s = Scratch::new("race");
        let names = ["a/1.npy", "b/2.npy", "c/3.npy", "d/4.npy"];
        for name in names {
            s.file(&format!("cache/decoded/{name}"));
            s.file(&format!("outside/{name}"));
        }
        let root = s.0.join("cache/decoded");
        let mut found = tiles(&root);
        assert_eq!(found.len(), 4);
        fs::remove_dir_all(root.join("a")).unwrap();
        std::os::unix::fs::symlink(s.0.join("outside/a"), root.join("a")).unwrap();
        fs::remove_file(root.join("b/2.npy")).unwrap();
        fs::remove_file(root.join("c/3.npy")).unwrap();
        fs::create_dir(root.join("c/3.npy")).unwrap();
        fs::remove_file(root.join("d/4.npy")).unwrap();
        std::os::unix::fs::symlink(s.0.join("outside/d/4.npy"), root.join("d/4.npy")).unwrap();
        trim(&mut found, 0., |file| remove_below(&root, file));
        assert!(names.iter().all(|n| s.0.join("outside").join(n).exists()));
        assert!(root.join("c/3.npy").is_dir());
        assert!(fs::symlink_metadata(root.join("d/4.npy")).is_err());
        assert!(!remove_below(&root, &s.0.join("outside/a/1.npy")));
    }
}
