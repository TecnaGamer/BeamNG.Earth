//! Snapshot the mounted replacements before deciding which DDS files to prefill.
//! Exclude the mod itself, renamed copies and entries the game has disabled.
use std::{
    collections::HashSet,
    fs, io,
    path::{Path, PathBuf},
};

const CODE: &str = "lua/ge/extensions/beamngEarth/";
const MOD: &str = "beamng_earth";

pub fn material(rel: &str) -> bool {
    rel.starts_with("assets/materials/") || rel.starts_with("levels/")
}

#[derive(Default)]
pub struct Snapshot {
    pub found: HashSet<String>,
    pub archives: Vec<PathBuf>,
    pub errors: Vec<(PathBuf, io::Error)>,
}

impl Snapshot {
    // Walk iteratively to bound stack usage. Never follow links to directories.
    // Only an absent top-level mods folder is known to be empty.
    pub fn scan(mods: &Path, off: &HashSet<String>) -> Self {
        let mut out = Self::default();
        let mut stack = vec![(mods.to_owned(), None::<PathBuf>)];
        while let Some((dir, root)) = stack.pop() {
            let entries = match fs::read_dir(&dir) {
                Ok(entries) => entries,
                Err(e) if dir == mods && e.kind() == io::ErrorKind::NotFound => continue,
                Err(e) => {
                    out.errors.push((dir, e));
                    continue;
                }
            };
            for result in entries {
                let entry = match result {
                    Ok(entry) => entry,
                    Err(e) => {
                        out.errors.push((dir.clone(), e));
                        continue;
                    }
                };
                let path = entry.path();
                let kind = match entry.file_type() {
                    Ok(t) => t,
                    Err(e) => {
                        out.errors.push((path, e));
                        continue;
                    }
                };
                if kind.is_symlink() && path.is_dir() {
                    continue;
                }
                if let Some(base) = &root {
                    if kind.is_dir() {
                        stack.push((path, root.clone()));
                        continue;
                    }
                    if let Ok(suffix) = path.strip_prefix(base) {
                        let rel = suffix
                            .to_string_lossy()
                            .replace(std::path::MAIN_SEPARATOR, "/")
                            .to_lowercase();
                        if material(&rel) {
                            out.found.insert(rel);
                        }
                    }
                    continue;
                }
                let name = entry.file_name();
                let lower = name.to_string_lossy().to_lowercase();
                if kind.is_dir() {
                    if dir.strip_prefix(mods) == Ok(Path::new("unpacked")) {
                        if name != MOD && !off.contains(&lower) && !path.join(CODE).is_dir() {
                            stack.push((path.clone(), Some(path)));
                        }
                    } else {
                        stack.push((path, None))
                    }
                } else if let Some(id) = lower.strip_suffix(".zip") {
                    // As in the existing snapshot, disabled IDs use the base
                    // name even when a zip is in a subdirectory.
                    if id != MOD && !off.contains(id) {
                        out.archives.push(path)
                    }
                }
            }
        }
        out
    }
}

#[derive(Default)]
pub struct Archive {
    files: Vec<String>,
    ours: bool,
}
impl Archive {
    // A marker near the end disqualifies the entire archive. Never allocate
    // normalized strings for unrelated entries in large vehicle/sound zips.
    pub fn visit(&mut self, raw: &str) -> bool {
        let name = raw.trim_start_matches(['/', '\\']);
        let prefix = name.as_bytes().first().map(u8::to_ascii_lowercase);
        if !matches!(prefix, Some(b'l' | b'a') | Some(128..=255)) {
            return true;
        }
        let rel = if name.contains('\\') {
            name.replace('\\', "/").to_lowercase()
        } else {
            name.to_lowercase()
        };
        if rel.starts_with("lua/ge/extensions/beamngearth/") {
            self.ours = true;
            return false;
        }
        if material(&rel) {
            self.files.push(rel)
        }
        true
    }
    pub fn finish(self, found: &mut HashSet<String>) {
        if !self.ours {
            found.extend(self.files)
        }
    }
}

pub fn replacement<E>(
    user: &Path,
    vfs: &str,
    unknown: bool,
    found: impl FnOnce(&str) -> Result<bool, E>,
) -> Result<bool, E> {
    let rel = vfs.trim_start_matches('/');
    let key = rel.to_lowercase();
    Ok(found(&key)?
        || (unknown && material(&key))
        || ((vfs.starts_with("/assets/") || vfs.starts_with("/levels/"))
            && user.join(rel).is_file()))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn late_marker_discards_only_its_own_files() {
        let mut set = HashSet::from(["levels/good".to_string()]);
        let mut a = Archive::default();
        assert!(a.visit(r"\LeVeLs\skipped"));
        assert!(!a.visit(CODE));
        a.finish(&mut set);
        assert_eq!(set.len(), 1);
        let mut b = Archive::default();
        b.visit(r"///Assets\Materials\A.png");
        b.visit("levels2/ignored");
        b.finish(&mut set);
        assert!(set.contains("assets/materials/a.png"));
        assert_eq!(set.len(), 2);
    }
    #[test]
    fn unknowns_cover_only_replaceable_sources() {
        let check = |s| replacement(Path::new(""), s, true, |_| Ok::<_, ()>(false)).unwrap();
        assert!(check("/LEVELS/one"));
        assert!(check("//ASSETS/materials/one"));
        assert!(!check("/temp/one"));
    }
}
