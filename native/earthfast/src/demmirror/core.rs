//! Directory accounting for the decoded elevation mirror. A prune runs
//! without the Python interpreter and never follows directory links.
use std::{
    fs,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

fn seconds(time: SystemTime) -> f64 {
    match time.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_secs_f64(),
        Err(e) => -e.duration().as_secs_f64(),
    }
}

pub fn fresh(path: &Path, now: f64, max_age: f64) -> bool {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .is_ok_and(|t| now - seconds(t) <= max_age)
}

pub fn due(written: f64, last: f64, now: f64, mb: f64, interval: f64) -> bool {
    written >= mb * 1e6 / 8. && now - last >= interval
}

struct Entry {
    time: f64,
    bytes: u64,
    path: PathBuf,
}

fn trim(entries: &mut [Entry], mb: f64, mut remove: impl FnMut(&Path) -> bool) {
    let mut total = entries.iter().map(|f| u128::from(f.bytes)).sum::<u128>();
    if total as f64 <= mb * 1e6 {
        return;
    }
    // Preserve Python's sorted((st_mtime, st_size, path)) tie breakers.
    entries.sort_unstable_by(|a, b| {
        a.time
            .total_cmp(&b.time)
            .then_with(|| a.bytes.cmp(&b.bytes))
            .then_with(|| a.path.cmp(&b.path))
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

pub fn prune(cache: &Path, mb: f64) {
    if !mb.is_finite() || mb < 0. {
        return;
    }
    let mut stack = vec![cache.join("decoded")];
    let mut entries = Vec::new();
    while let Some(dir) = stack.pop() {
        if !fs::symlink_metadata(&dir).is_ok_and(|m| m.is_dir()) {
            continue;
        }
        let Ok(children) = fs::read_dir(dir) else {
            continue;
        };
        for child in children.flatten() {
            let Ok(kind) = child.file_type() else {
                continue;
            };
            if kind.is_dir() {
                stack.push(child.path());
            } else if kind.is_file() {
                let name = child.file_name();
                let bytes = name.as_encoded_bytes();
                if !bytes.ends_with(b".f32z") && !bytes.ends_with(b".npy") {
                    continue;
                }
                let Ok(meta) = child.metadata() else { continue };
                let Ok(time) = meta.modified() else { continue };
                entries.push(Entry {
                    time: seconds(time),
                    bytes: meta.len(),
                    path: child.path(),
                });
            }
        }
    }
    trim(&mut entries, mb, |path| fs::remove_file(path).is_ok());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_limit_and_interval() {
        assert!(due(125_000., 3., 123., 1., 120.));
        assert!(!due(125_000., 3., 122.999, 1., 120.));
        assert!(!due(124_999., 3., 123., 1., 120.));
    }

    #[test]
    fn ties_are_ordered_and_failed_removals_do_not_count() {
        let mut entries =
            [(2., 3, "z"), (1., 4, "a"), (1., 3, "c"), (1., 3, "b")].map(|(time, bytes, name)| {
                Entry {
                    time,
                    bytes,
                    path: PathBuf::from(name),
                }
            });
        trim(&mut entries, 13. / 1e6, |_| panic!("at budget"));
        let mut names = Vec::new();
        trim(&mut entries, 11. / 1e6, |p| {
            names.push(p.to_owned());
            p != Path::new("b")
        });
        assert_eq!(names, ["b", "c", "a"].map(PathBuf::from));
    }

    #[test]
    fn mirror_only_regular_rasters() {
        let root = std::env::temp_dir().join(format!(
            "demmirror-test-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        let dir = root.join("decoded/v1");
        fs::create_dir_all(&dir).unwrap();
        for path in [
            root.join("outside.npy"),
            dir.join("a.f32z"),
            dir.join("b.npy"),
            dir.join("c.npy.claim"),
        ] {
            fs::write(path, b"xyz").unwrap();
        }
        #[cfg(unix)]
        std::os::unix::fs::symlink(&root, dir.join("outside")).unwrap();
        prune(&root, 0.);
        assert!(root.join("outside.npy").exists());
        assert!(dir.join("c.npy.claim").exists());
        assert!(!dir.join("a.f32z").exists());
        assert!(!dir.join("b.npy").exists());
        fs::remove_dir_all(root).unwrap();
    }
}
