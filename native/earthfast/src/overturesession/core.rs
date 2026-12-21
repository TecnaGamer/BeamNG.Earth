//! Local release hints for the supervisor, world server and offline builders.
//! Never read more than the switch budget plus one byte, even if it grows.
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::Path,
    sync::atomic::{AtomicU64, Ordering},
    time::UNIX_EPOCH,
};

pub fn bounded(path: &Path, max: usize) -> Option<Vec<u8>> {
    let file = File::open(path).ok()?;
    let size = file.metadata().ok()?.len();
    if size > max as u64 {
        return None;
    }
    let mut bytes = Vec::with_capacity(size as usize);
    file.take((max as u64).saturating_add(1))
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() <= max).then_some(bytes)
}

pub fn fresh(path: &Path, now: f64, ttl: f64) -> bool {
    let Ok(time) = fs::metadata(path).and_then(|m| m.modified()) else {
        return false;
    };
    let ns = match time.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    };
    let written = ns.div_euclid(1_000_000_000) as f64 + ns.rem_euclid(1_000_000_000) as f64 * 1e-9;
    now - written < ttl
}

// The switch and the last successful session can be published concurrently
// by independent processes. A temporary file is never shared or truncated.
pub fn publish(path: &Path, data: &[u8]) -> io::Result<()> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .ok_or(io::ErrorKind::InvalidInput)?;
    fs::create_dir_all(parent)?;
    let mut options = OpenOptions::new();
    options.create_new(true).write(true);
    loop {
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        let temp = parent.join(format!(".overture-{}-{id}.tmp", std::process::id()));
        if temp == path {
            continue;
        }
        let mut file = match options.open(&temp) {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            result => result?,
        };
        let result = file.write_all(data);
        drop(file);
        let result = result.and_then(|_| fs::rename(&temp, path));
        if result.is_err() {
            let _ = fs::remove_file(temp);
        }
        return result;
    }
}

pub fn reject(path: &Path) {
    if let Some(folder) = path.parent() {
        if fs::create_dir_all(folder).is_ok() {
            // Rejections are permanent. Never truncate an earlier marker.
            let _ = OpenOptions::new().write(true).create_new(true).open(path);
        }
    }
}

pub fn listed(href: &str, absolute: &str, relative: &str) -> bool {
    href == absolute || href == relative
}

pub fn wait(deadline: f64, now: f64) -> f64 {
    (deadline - now).max(0.0)
}
pub fn ready(when: f64, deadline: f64) -> bool {
    when <= deadline
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_atomic_cache_and_permanent_marker() {
        let dir = std::env::temp_dir().join(format!("overturesession-test-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("cdn.json");
        assert!(bounded(&path, 16).is_none());
        publish(&path, b"{}").unwrap();
        assert_eq!(bounded(&path, 2).unwrap(), b"{}");
        assert!(bounded(&path, 1).is_none());
        let mut handles = Vec::new();
        for i in 1..=8 {
            let path = path.clone();
            handles.push(std::thread::spawn(move || {
                publish(&path, &[i; 4096]).unwrap()
            }));
        }
        for thread in handles {
            thread.join().unwrap();
        }
        let bytes = bounded(&path, 4096).unwrap();
        assert_eq!(bytes, vec![bytes[0]; 4096]);
        let blocked = dir.join("reject");
        fs::create_dir(&blocked).unwrap();
        assert!(publish(&blocked, b"bad").is_err());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 2);
        let marker = blocked.join("2099-01-01.0");
        reject(&marker);
        assert!(marker.is_file());
        fs::write(&marker, b"kept").unwrap();
        reject(&marker);
        assert_eq!(fs::read(marker).unwrap(), b"kept");
        fs::remove_dir_all(dir).unwrap();
    }
    #[test]
    fn strict_deadline_and_exact_links() {
        assert!(ready(2., 2.));
        assert!(!ready(2.01, 2.));
        assert_eq!(wait(3., 2.), 1.);
        assert_eq!(wait(2., 4.), 0.);
        assert!(listed("./a", "source/a", "./a"));
        assert!(!listed("prefix/source/a", "source/a", "./a"));
    }
}
