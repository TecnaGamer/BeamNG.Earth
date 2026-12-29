//! Bounded DDS installation, independent of the Python installer.
//! The plan has already applied the opt-in flags and resolved cliff sources.
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

pub type Job = (String, String, String, String, String);
pub struct Texture {
    pub name: String,
    pub key: String,
    pub dest: PathBuf,
    pub source: String,
    pub format: String,
    pub role: String,
    pub derive: String,
    pub keep: bool,
    pub fallback: Option<(String, String)>,
}

impl Texture {
    // The codec takes text paths. A lossy one would write into another folder.
    fn job(&self, source: &str) -> io::Result<Job> {
        let dest = self.dest.to_str().ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                format!("not a Unicode path: {}", self.dest.display()),
            )
        })?;
        Ok((
            source.to_owned(),
            dest.to_owned(),
            self.format.clone(),
            self.role.clone(),
            self.derive.clone(),
        ))
    }
}

pub struct Stamp {
    pub name: String,
    pub key: String,
    pub size: u64,
    pub sha256: String,
}

fn read(file: &mut File, buf: &mut [u8]) -> io::Result<usize> {
    loop {
        match file.read(buf) {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            n => return n,
        }
    }
}

// Don't retain a full DDS in either direction. Reuse a single buffer for
// all reads, including the digest pass over kept files.
pub struct Files(Vec<u8>);
impl Files {
    pub fn new() -> Self {
        Self(vec![0; 128 * 1024])
    }

    fn digest(&mut self, path: &Path) -> io::Result<String> {
        let mut file = File::open(path)?;
        let mut h = Sha256::new();
        loop {
            let n = read(&mut file, &mut self.0)?;
            if n == 0 {
                break;
            }
            h.update(&self.0[..n]);
        }
        Ok(format!("{:x}", h.finalize()))
    }

    pub fn matches(&mut self, path: &Path, size: u64, digest: &str) -> bool {
        fs::metadata(path).is_ok_and(|m| m.is_file() && m.len() == size)
            && self.digest(path).is_ok_and(|actual| actual == digest)
    }

    fn copy(&mut self, from: &Path, to: &Path) -> io::Result<()> {
        let mut src = File::open(from)?;
        crate::texture_output::publish(to, |mut dst| loop {
            let n = read(&mut src, &mut self.0)?;
            if n == 0 {
                return Ok(());
            }
            dst.write_all(&self.0[..n])?;
        })
    }
}

pub struct ResultSet {
    pub encoded: usize,
    pub cached: usize,
    pub errors: Vec<String>,
    pub stamp: Vec<Stamp>,
}

pub trait Encoder {
    type Error: From<io::Error>;
    fn encode(&mut self, jobs: Vec<Job>, threads: usize) -> Result<Vec<String>, Self::Error>;
    fn retry(&mut self, name: &str) -> Result<(), Self::Error>;
    fn switched(&mut self, name: &str) -> Result<(), Self::Error>;
}

/// Copy hits first. The codec bounds decoded levels and encoded outputs
/// by batch size. Never publish a partial stamp after a failed encode.
pub fn build<E: Encoder>(
    mut plan: Vec<Texture>,
    cache: Option<&Path>,
    limit: usize,
    threads: usize,
    encoder: &mut E,
) -> Result<ResultSet, E::Error> {
    if limit == 0 {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "empty texture batch").into());
    }
    plan.sort_by(|a, b| a.name.cmp(&b.name));
    let mut files = Files::new();
    let mut jobs = vec![];
    let mut result = ResultSet {
        encoded: 0,
        cached: 0,
        errors: vec![],
        stamp: vec![],
    };
    for (i, t) in plan.iter().enumerate() {
        if t.keep {
            continue;
        }
        if let Some(dir) = cache {
            let hit = dir.join(format!("{}.dds", t.key));
            if hit.is_file() {
                files.copy(&hit, &t.dest)?;
                result.cached += 1;
                continue;
            }
        }
        jobs.push(i);
    }
    result.encoded = jobs.len();
    for batch in jobs.chunks(limit) {
        let inputs = batch
            .iter()
            .map(|&i| plan[i].job(&plan[i].source))
            .collect::<io::Result<Vec<_>>>()?;
        let errs = encoder.encode(inputs, threads)?;
        if errs.len() != batch.len() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "missing texture encoder results",
            )
            .into());
        }
        for (&i, mut err) in batch.iter().zip(errs) {
            let t = &mut plan[i];
            if err.is_empty() {
                continue;
            }
            if let Some((source, key)) = t.fallback.take() {
                encoder.retry(&t.name)?;
                err = encoder
                    .encode(vec![t.job(&source)?], 1)?
                    .into_iter()
                    .next()
                    .ok_or_else(|| {
                        io::Error::new(io::ErrorKind::InvalidData, "missing fallback result")
                    })?;
                if err.is_empty() {
                    t.key = key;
                    encoder.switched(&t.name)?;
                    continue;
                }
            }
            if result.errors.len() < 10 {
                result.errors.push(format!("{}: {err}", t.name));
            }
        }
    }
    if !result.errors.is_empty() {
        return Ok(result);
    }
    // Both lists are sorted. Advance once rather than searching all
    // encoded filenames again for each installed texture.
    let mut pending = jobs.into_iter().peekable();
    for (i, t) in plan.into_iter().enumerate() {
        let size = fs::metadata(&t.dest)?.len();
        let sha256 = files.digest(&t.dest)?;
        if pending.next_if_eq(&i).is_some() {
            if let Some(dir) = cache {
                let hit = dir.join(format!("{}.dds", t.key));
                if !hit.is_file() {
                    files.copy(&t.dest, &hit)?;
                }
            }
        }
        result.stamp.push(Stamp {
            name: t.name,
            key: t.key,
            size,
            sha256,
        });
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn streaming_copy_replaces_a_longer_file_and_checks_its_contents() {
        let root = std::env::temp_dir().join(format!("earth-dds-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let (src, dst) = (root.join("src"), root.join("dst"));
        let data = vec![127u8; 300_001];
        let hash = format!("{:x}", Sha256::digest(&data));
        fs::write(&src, &data).unwrap();
        fs::write(&dst, vec![0; 400_000]).unwrap();
        let foreign = root.join("dst.tmp");
        fs::write(&foreign, b"unrelated").unwrap();
        let mut files = Files::new();
        files.copy(&src, &dst).unwrap();
        assert!(files.matches(&dst, 300_001, &hash));
        assert!(!files.matches(&dst, 300_001, "different"));
        assert!(!files.matches(&dst, 1, &hash));
        assert_eq!(fs::read(&foreign).unwrap(), b"unrelated");
        fs::remove_file(foreign).unwrap();
        fs::remove_file(src).unwrap();
        fs::remove_file(dst).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
