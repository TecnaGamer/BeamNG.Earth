//! Local-only cliff output cache. Trusted filenames come from the recipe, never
//! from a previous run's stamp. Only the stamp is a commit marker.
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::Path,
    sync::atomic::{AtomicU64, Ordering},
};

pub const STAMP: &str = "sources.json";
pub const CHUNK: usize = 128 * 1024;

pub fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}

// Pure native I/O runs detached. Poll the process exit flag between chunks
// and before committing files. No Python object or callback is involved.
fn running() -> io::Result<()> {
    if super::exiting() {
        Err(io::Error::new(
            io::ErrorKind::Interrupted,
            "stock preparation stopped",
        ))
    } else {
        Ok(())
    }
}

pub fn stamp(dir: &Path) -> io::Result<String> {
    running()?;
    let mut file = File::open(dir.join(STAMP))?;
    let mut data = Vec::new();
    let mut buf = vec![0; CHUNK];
    loop {
        running()?;
        match file.read(&mut buf) {
            Ok(0) => {
                return String::from_utf8(data)
                    .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
            }
            Ok(n) => data.extend_from_slice(&buf[..n]),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
}

pub fn output_digest(data: &[u8]) -> io::Result<String> {
    let mut hash = Sha256::new();
    for block in data.chunks(CHUNK) {
        running()?;
        hash.update(block);
    }
    Ok(format!("{:x}", hash.finalize()))
}

fn output_name(name: &str) -> bool {
    !name.is_empty()
        && !name.starts_with('.')
        && !name.eq_ignore_ascii_case(STAMP)
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_'))
}

fn matches(path: &Path, expected: &str, buf: &mut [u8]) -> io::Result<bool> {
    running()?;
    let mut file = File::open(path)?;
    let mut hash = Sha256::new();
    loop {
        running()?;
        match file.read(buf) {
            Ok(0) => return Ok(format!("{:x}", hash.finalize()) == expected),
            Ok(n) => hash.update(&buf[..n]),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
}

pub fn valid(dir: &Path, outputs: &[(String, String)]) -> bool {
    let mut buf = vec![0; CHUNK];
    outputs.iter().all(|(name, hash)| {
        output_name(name) && matches(&dir.join(name), hash, &mut buf).unwrap_or(false)
    })
}

// Create beside the final output so rename stays atomic even across volumes.
// Never reuse or clean up a temp file that belongs to another preparation.
fn replace(dir: &Path, name: &str, data: &[u8]) -> io::Result<()> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    loop {
        running()?;
        let nonce = NEXT.fetch_add(1, Ordering::Relaxed);
        let tmp = dir.join(format!(".stock-{}-{nonce}.tmp", std::process::id()));
        let mut file = match options.open(&tmp) {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            other => other?,
        };
        let result = data.chunks(CHUNK).try_for_each(|block| {
            running()?;
            file.write_all(block)
        });
        drop(file);
        let result = result
            .and_then(|_| running())
            .and_then(|_| fs::rename(&tmp, dir.join(name)));
        if result.is_err() {
            let _ = fs::remove_file(tmp);
        }
        return result;
    }
}

pub fn publish(dir: &Path, outputs: &[(&str, &[u8])], stamp: &[u8]) -> io::Result<()> {
    if outputs.iter().any(|(name, _)| !output_name(name)) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "invalid stock asset filename",
        ));
    }
    running()?;
    fs::create_dir_all(dir)?;
    for &(name, data) in outputs {
        replace(dir, name, data)?;
    }
    replace(dir, STAMP, stamp)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_local_outputs() {
        for name in [
            "",
            ".",
            "../source.dds",
            "dir/file",
            r"dir\file",
            "c:other",
            "Sources.json",
        ] {
            assert!(!output_name(name));
        }
        assert!(output_name("detail.data.dds"));
        assert!(output_name("s_rocks_desert_collection_01.cdae"));
    }

    #[test]
    fn streaming_and_partial_publication() {
        let dir = std::env::temp_dir().join(format!("stockassets-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let collision = dir.join(format!(".stock-{}-0.tmp", std::process::id()));
        fs::write(&collision, b"keep").unwrap();
        let data = vec![9; CHUNK * 2 + 1];
        let expected = vec![("a".into(), digest(&data)), ("b".into(), digest(b""))];
        publish(&dir, &[("a", &data), ("b", b"")], b"old").unwrap();
        assert!(valid(&dir, &expected));
        assert_eq!(fs::read(&collision).unwrap(), b"keep");
        fs::create_dir(dir.join("blocked")).unwrap();
        assert!(publish(&dir, &[("a", b"changed"), ("blocked", b"bad")], b"new").is_err());
        assert!(!valid(&dir, &expected));
        assert_eq!(fs::read(dir.join(STAMP)).unwrap(), b"old");
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 5);
        publish(&dir, &[("a", &data), ("b", b"")], b"new").unwrap();
        assert!(valid(&dir, &expected));
        assert_eq!(fs::read(dir.join(STAMP)).unwrap(), b"new");
        fs::remove_dir_all(&dir).unwrap();
    }
}
