//! Publish a complete DDS in one rename, for encoded and cached files alike.
use std::{
    fs::{self, File},
    io,
    path::Path,
    sync::atomic::{AtomicU64, Ordering},
};

struct Pending<'a> {
    path: &'a Path,
    published: bool,
}

impl Drop for Pending<'_> {
    fn drop(&mut self) {
        if !self.published {
            let _ = fs::remove_file(self.path);
        }
    }
}

pub(crate) fn publish(dest: &Path, write: impl FnOnce(File) -> io::Result<()>) -> io::Result<()> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    if let Some(parent) = dest.parent() {
        fs::create_dir_all(parent)?;
    }
    for _ in 0..64 {
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        let tmp = dest.with_file_name(format!(".bnge-dds-{}-{id}.tmp", std::process::id()));
        if tmp == dest {
            continue;
        }
        let file = match File::create_new(&tmp) {
            Ok(file) => file,
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        };
        // Arm cleanup only after exclusive creation. The writer owns the
        // handle so it closes before either cleanup or rename on Windows.
        let mut pending = Pending {
            path: &tmp,
            published: false,
        };
        write(file)?;
        fs::rename(&tmp, dest)?;
        pending.published = true;
        return Ok(());
    }
    Err(io::Error::new(
        io::ErrorKind::AlreadyExists,
        "no free DDS temporary file",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn previous_texture_survives_partial_writes_and_competing_publishers() {
        let root = std::env::temp_dir().join(format!("earth-dds-publish-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let dest = root.join("tile.dds");
        fs::write(&dest, b"original").unwrap();
        let failed = publish(&dest, |mut file| {
            file.write_all(b"incomplete")?;
            assert_eq!(fs::read(&dest)?, b"original");
            Err(io::Error::other("interrupted"))
        });
        assert!(failed.is_err());
        assert_eq!(fs::read(&dest).unwrap(), b"original");
        publish(&dest, |mut file| {
            file.write_all(b"new")?;
            publish(&dest, |mut other| other.write_all(b"competing"))?;
            assert_eq!(fs::read(&dest)?, b"competing");
            file.write_all(b" data")
        })
        .unwrap();
        assert_eq!(fs::read(&dest).unwrap(), b"new data");
        fs::remove_file(&dest).unwrap();
        fs::create_dir(&dest).unwrap();
        assert!(publish(&dest, |mut f| f.write_all(b"cannot replace a directory")).is_err());
        fs::remove_dir(&dest).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
