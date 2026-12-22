//! Validate the entire optional pack before resolving any individual source.
//! The vector preserves manifest order. The set is used for membership only.
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs::{self, File},
    io::{self, Read},
    path::Path,
};

pub fn digest(body: &[u8]) -> String {
    format!("{:x}", Sha256::digest(body))
}

pub struct Source {
    pub name: String,
    pub size: u64,
    digest: String,
}

pub struct Manifest {
    pub files: Vec<Source>,
    seen: HashSet<String>,
    remaining: u64,
    max_source: u64,
}

impl Manifest {
    pub fn new(max_source: u64, max_pack: u64) -> Self {
        Self {
            files: Vec::new(),
            seen: HashSet::new(),
            remaining: max_pack,
            max_source,
        }
    }

    pub fn add(
        &mut self,
        allowed_name: Option<String>,
        size: u64,
        hash: &str,
    ) -> Result<(), &'static str> {
        let Some(name) = allowed_name else {
            return Err("invalid texture file entry");
        };
        if size == 0 || size > self.max_source || !self.seen.insert(name.clone()) {
            return Err("invalid texture file entry");
        }
        if hash.len() != 64 || !hash.bytes().all(|c| matches!(c,b'0'..=b'9'|b'a'..=b'f')) {
            return Err("invalid texture digest");
        }
        self.remaining = self
            .remaining
            .checked_sub(size)
            .ok_or("texture pack exceeds size limit")?;
        self.files.push(Source {
            name,
            size,
            digest: hash.to_owned(),
        });
        Ok(())
    }
}

pub const BUFFER: usize = 128 * 1024;

impl Source {
    pub fn basename(&self) -> String {
        format!("{}.webp", self.digest)
    }
    pub fn matches(&self, body: &[u8]) -> bool {
        body.len() as u64 == self.size && digest(body) == self.digest
    }

    pub fn cached(&self, path: &Path, scratch: &mut [u8]) -> bool {
        !scratch.is_empty() && self.verify(path, scratch).unwrap_or(false)
    }

    fn verify(&self, path: &Path, scratch: &mut [u8]) -> io::Result<bool> {
        let metadata = fs::metadata(path)?;
        if !metadata.is_file() || metadata.len() != self.size {
            return Ok(false);
        }
        let mut file = File::open(path)?;
        let mut h = Sha256::new();
        // Don't consume more than the declared length plus one byte even
        // if the cached file grows or is replaced after the size check.
        let mut left = self.size;
        while left > 0 {
            let n = left.min(scratch.len() as u64) as usize;
            file.read_exact(&mut scratch[..n])?;
            h.update(&scratch[..n]);
            left -= n as u64;
        }
        let mut tail = [0];
        let eof = loop {
            match file.read(&mut tail) {
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                n => break n? == 0,
            }
        };
        Ok(eof && format!("{:x}", h.finalize()) == self.digest)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn validate_before_fetch() {
        let mut m = Manifest::new(4, 6);
        let hash = digest(b"test");
        assert!(m.add(None, 4, &hash).is_err());
        assert!(m.add(Some("a".into()), 5, &hash).is_err());
        m.add(Some("a".into()), 4, &hash).unwrap();
        assert_eq!(
            m.add(Some("a".into()), 1, &hash),
            Err("invalid texture file entry")
        );
        assert_eq!(
            m.add(Some("b".into()), 1, &hash.to_uppercase()),
            Err("invalid texture digest")
        );
        assert_eq!(
            m.add(Some("c".into()), 3, &hash),
            Err("texture pack exceeds size limit")
        );
        assert_eq!(m.files.len(), 1);
        assert!(m.files[0].matches(b"test"));
        assert!(!m.files[0].matches(b"tEst"));
    }

    #[test]
    fn streamed_hash_checks_every_byte() {
        let mut bytes = vec![42; 2 * BUFFER + 1];
        let s = Source {
            name: "natural".into(),
            size: bytes.len() as u64,
            digest: digest(&bytes),
        };
        let dir = std::env::temp_dir().join(format!("cliff-source-test-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join(s.basename());
        let mut scratch = vec![0; BUFFER];
        assert!(!s.cached(&path, &mut scratch));
        fs::write(&path, &bytes).unwrap();
        assert!(s.cached(&path, &mut scratch));
        bytes[2 * BUFFER] = 43;
        fs::write(&path, &bytes).unwrap();
        assert!(!s.cached(&path, &mut scratch));
        fs::remove_file(path).unwrap();
        fs::remove_dir(dir).unwrap();
    }
}
