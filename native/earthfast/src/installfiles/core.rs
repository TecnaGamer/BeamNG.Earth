//! Managed mod comparison. The installer can read its bundled source and the
//! installed copy without retaining an entire sound, image or model in memory.
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    ffi::OsString,
    fs::{self, File},
    io::{self, Read},
    path::{Path, PathBuf},
};

const BUFFER: usize = 128 * 1024;

/// os.walk's top-down traversal with each directory sorted. A link to a file
/// counts as a file. A link to a directory is never descended into.
fn walk<E>(root: &Path, mut visit: impl FnMut(PathBuf) -> Result<(), E>) -> Result<(), E> {
    let mut pending = vec![PathBuf::new()];
    while let Some(dir) = pending.pop() {
        let Ok(entries) = fs::read_dir(root.join(&dir)) else {
            continue;
        };
        let mut folders = Vec::new();
        let mut files = Vec::new();
        for entry in entries.flatten() {
            let kind = entry.file_type().ok();
            if kind.is_some_and(|kind| kind.is_dir()) {
                folders.push(entry.file_name());
            } else if !kind.is_some_and(|kind| kind.is_symlink()) || !entry.path().is_dir() {
                files.push(entry.file_name());
            }
        }
        folders.sort_unstable();
        files.sort_unstable();
        for name in files {
            visit(dir.join(name))?;
        }
        pending.extend(folders.into_iter().rev().map(|name| dir.join(name)));
    }
    Ok(())
}

fn read(file: &mut File, buf: &mut [u8]) -> io::Result<usize> {
    loop {
        match file.read(buf) {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            n => return n,
        }
    }
}

fn digest(path: &Path, buf: &mut [u8]) -> io::Result<[u8; 32]> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    loop {
        let n = read(&mut file, buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hasher.finalize().into())
}

#[derive(Debug)]
pub enum Error {
    Encoding(OsString),
    Read(PathBuf, io::Error),
}

/// The native walk and the PathLike adapter feed the same bounded reader.
pub struct Tree {
    buffer: Vec<u8>,
    hash: Sha256,
}

impl Tree {
    pub fn new() -> Self {
        Self {
            buffer: vec![0; BUFFER],
            hash: Sha256::new(),
        }
    }

    pub fn file(&mut self, full: PathBuf, name: &[u8]) -> Result<(), Error> {
        let body = digest(&full, &mut self.buffer).map_err(|e| Error::Read(full, e))?;
        self.hash.update(name);
        self.hash.update(body);
        Ok(())
    }

    pub fn finish(self) -> String {
        format!("{:x}", self.hash.finalize())
    }
}

pub fn tree_hash(root: &Path, skip: &HashSet<String>) -> Result<String, Error> {
    let mut tree = Tree::new();
    walk(root, |rel| {
        let Some(name) = rel.to_str() else {
            return Err(Error::Encoding(rel.into_os_string()));
        };
        #[cfg(windows)]
        let normalized = name.replace('\\', "/");
        #[cfg(windows)]
        let name = normalized.as_str();
        if !skip.contains(name) {
            tree.file(root.join(&rel), name.as_bytes())?;
        }
        Ok(())
    })?;
    Ok(tree.finish())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn names_precede_digests_and_files_precede_folders() {
        let root = std::env::temp_dir().join(format!("bnge-install-hash-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("a")).unwrap();
        fs::write(root.join("a/file"), b"data").unwrap();
        fs::write(root.join("z"), b"text").unwrap();
        fs::write(root.join("ignore"), b"generated").unwrap();
        let hash = tree_hash(&root, &HashSet::from(["ignore".into()])).unwrap();
        let expected = Sha256::new()
            .chain_update(b"z")
            .chain_update(Sha256::digest(b"text"))
            .chain_update(b"a/file")
            .chain_update(Sha256::digest(b"data"))
            .finalize();
        assert_eq!(hash, format!("{expected:x}"));
        fs::remove_dir_all(root).unwrap();
    }
}
