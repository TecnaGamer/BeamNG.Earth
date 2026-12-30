//! Cross-process snow pack decisions compatible with pagesdata.session_take.
//! The launcher owns the session folder. Never create a session or overwrite
//! an existing decision, including an unreadable or negative decision.
use crate::snowpack::{hex, sha256};
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::{self, ErrorKind, Read, Write},
    path::{Path, PathBuf},
    process, thread,
    time::{Duration, SystemTime},
};

const LIMIT: usize = 256 * 1024;

#[derive(Debug)]
pub struct Session {
    dir: PathBuf,
}

impl Session {
    /// Only an existing, direct child of this cache's session root qualifies.
    pub fn open(cache: &Path, folder: &Path) -> Option<Self> {
        let base = cache.canonicalize().ok()?.join("pagesdata").join("session");
        if folder.parent()?.canonicalize().ok()? != base {
            return None;
        }
        let session = Self {
            dir: base.join(folder.file_name()?),
        };
        session.intact().then_some(session)
    }

    fn intact(&self) -> bool {
        self.dir.is_dir() && self.dir.canonicalize().is_ok_and(|p| p == self.dir)
    }

    /// The callback may race another process. Only the first publication
    /// wins. A pinned session without a record must not consult a new index.
    pub fn take(&self, namespace: &str, decide: impl FnOnce() -> Option<String>) -> Option<String> {
        if namespace.len() != 64
            || !namespace
                .bytes()
                .all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f'))
            || !self.intact()
        {
            return None;
        }
        let ident = format!("snowpack|{namespace}");
        let name = hex(&sha256(ident.as_bytes())[..8]);
        let path = self.dir.join(format!("snowpack-{name}.json"));
        if let Some(existing) = read(&path).ok()? {
            return body(existing, &ident);
        }

        let (by, chosen) = match read(&self.dir.join("_pins.json")).ok()? {
            Some(marker) => {
                marker.get("idents")?.as_array()?;
                ("unpinned", None)
            }
            None => ("snowpack", decide()),
        };
        if !self.intact() || chosen.as_ref().is_some_and(|s| s.len() > LIMIT) {
            return None;
        }
        let at = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .ok()?
            .as_secs_f64();
        let record =
            json!({"ident": ident, "body": chosen, "by": by, "pid": process::id(), "at": at});
        let bytes = serde_json::to_vec(&record).ok()?;
        if bytes.len() > LIMIT {
            return None;
        }
        if publish(&path, &bytes).is_ok() {
            return chosen;
        }
        // A loser adopts the winner, never its own speculative answer.
        body(read(&path).ok()??, &ident)
    }
}

fn body(mut record: Value, ident: &str) -> Option<String> {
    if record.get("ident")?.as_str()? != ident {
        return None;
    }
    match record.get_mut("body")?.take() {
        Value::String(s) => Some(s),
        _ => None,
    }
}

fn read(path: &Path) -> io::Result<Option<Value>> {
    // A writer on a filesystem without hard links can briefly expose a
    // partial document. Wait only on incomplete JSON, at most two seconds.
    for attempt in 0..100 {
        let meta = match path.symlink_metadata() {
            Err(e) if e.kind() == ErrorKind::NotFound && attempt == 0 => return Ok(None),
            other => other?,
        };
        if !meta.is_file() || meta.len() > LIMIT as u64 {
            return Err(ErrorKind::InvalidData.into());
        }
        let mut data = Vec::with_capacity(meta.len() as usize);
        File::open(path)?
            .take(LIMIT as u64 + 1)
            .read_to_end(&mut data)?;
        if data.len() > LIMIT {
            return Err(ErrorKind::InvalidData.into());
        }
        match serde_json::from_slice(&data) {
            Ok(value) => return Ok(Some(value)),
            Err(e) if e.is_eof() => thread::sleep(Duration::from_millis(20)),
            Err(e) => return Err(e.into()),
        }
    }
    Err(ErrorKind::TimedOut.into())
}

fn publish(path: &Path, bytes: &[u8]) -> io::Result<()> {
    let mut nonce = [0; 16];
    getrandom::fill(&mut nonce).map_err(io::Error::other)?;
    let temp = path.with_extension(format!("{}.part", hex(&nonce)));
    let mut file = File::create_new(&temp)?;
    let write = file.write_all(bytes);
    drop(file);
    let result = write.and_then(|()| match fs::hard_link(&temp, path) {
        // On Windows as on Unix a hard link refuses to replace the winner.
        Err(e) if e.kind() != ErrorKind::AlreadyExists => File::create_new(path)?.write_all(bytes),
        other => other,
    });
    let _ = fs::remove_file(temp);
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Barrier;

    const NS: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            let mut id = [0; 16];
            getrandom::fill(&mut id).unwrap();
            let root = std::env::temp_dir().join(format!("pack-{}", hex(&id)));
            fs::create_dir(&root).unwrap();
            Self(root)
        }
        fn session(&self) -> Session {
            let d = self.0.join("pagesdata/session/shared-test");
            fs::create_dir_all(&d).unwrap();
            Session::open(&self.0, &d).unwrap()
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn first_publication_wins_for_independent_readers() {
        let root = Fixture::new();
        let s = root.session();
        let gate = Barrier::new(8);
        thread::scope(|scope| {
            let workers: Vec<_> = (0..8)
                .map(|i| {
                    let reader = Session::open(&root.0, &s.dir).unwrap();
                    let gate = &gate;
                    scope.spawn(move || {
                        reader
                            .take(NS, || {
                                gate.wait();
                                Some(format!("candidate {i}"))
                            })
                            .unwrap()
                    })
                })
                .collect();
            let mut values = workers.into_iter().map(|w| w.join().unwrap());
            let winner = values.next().unwrap();
            assert!(values.all(|v| v == winner));
            assert_eq!(s.take(NS, || panic!()).as_deref(), Some(winner.as_str()));
            assert!(winner.starts_with("candidate "));
        });
        assert_eq!(fs::read_dir(&s.dir).unwrap().count(), 1);
    }

    #[test]
    fn compatible_name_and_negative_decision() {
        let root = Fixture::new();
        let s = root.session();
        assert_eq!(s.take(NS, || None), None);
        assert_eq!(s.take(NS, || panic!("already pinned")), None);
        let path = s.dir.join("snowpack-0141d408adf57226.json");
        let v = read(&path).unwrap().unwrap();
        assert_eq!(v["ident"], format!("snowpack|{NS}"));
        assert_eq!(v["by"], "snowpack");
        assert!(v["body"].is_null());
        assert_eq!(v["pid"], process::id());
        assert!(v["at"].as_f64().unwrap() > 0.);
    }

    #[test]
    fn seeded_records_precede_the_marker_and_omissions_stay_empty() {
        let root = Fixture::new();
        let s = root.session();
        let ident = format!("snowpack|{NS}");
        let path = s.dir.join("snowpack-0141d408adf57226.json");
        let seed = json!({"ident":ident, "body":"chosen", "by":"pins"}).to_string();
        fs::write(&path, &seed).unwrap();
        fs::write(
            s.dir.join("_pins.json"),
            json!({"idents":[ident]}).to_string(),
        )
        .unwrap();
        assert_eq!(s.take(NS, || panic!()).as_deref(), Some("chosen"));
        assert_eq!(fs::read_to_string(path).unwrap(), seed);
        assert!(s.take(&"0".repeat(64), || panic!()).is_none());
        let v = read(&s.dir.join("snowpack-667385a96872438e.json"))
            .unwrap()
            .unwrap();
        assert_eq!(v["by"], "unpinned");
        assert!(v["body"].is_null());
    }

    #[test]
    fn invalid_input_never_repins_or_replaces_a_winner() {
        let root = Fixture::new();
        let s = root.session();
        let other = Fixture::new();
        assert!(Session::open(&other.0, &s.dir).is_none());
        assert!(Session::open(&root.0, &s.dir.join("missing")).is_none());
        fs::create_dir(s.dir.join("nested")).unwrap();
        assert!(Session::open(&root.0, &s.dir.join("nested")).is_none());
        for bad in ["../other", &"A".repeat(64), &"a".repeat(65)] {
            assert!(s.take(bad, || panic!()).is_none());
        }
        let path = s.dir.join("snowpack-0141d408adf57226.json");
        for bad in [
            b"!".to_vec(),
            br#"{"ident":"other","body":"wrong"}"#.to_vec(),
            vec![0; LIMIT + 1],
        ] {
            fs::write(&path, &bad).unwrap();
            assert!(s.take(NS, || panic!()).is_none());
            assert_eq!(fs::read(&path).unwrap(), bad);
        }
    }

    #[cfg(unix)]
    #[test]
    fn refuses_symlink_entries_and_redirected_sessions() {
        use std::os::unix::fs::symlink;
        let root = Fixture::new();
        let s = root.session();
        let other = Fixture::new();
        let outside = other.0.join("record");
        fs::write(
            &outside,
            json!({"ident":format!("snowpack|{NS}"), "body":"outside"}).to_string(),
        )
        .unwrap();
        symlink(outside, s.dir.join("snowpack-0141d408adf57226.json")).unwrap();
        assert!(s.take(NS, || panic!()).is_none());
        fs::rename(&s.dir, s.dir.with_file_name("old")).unwrap();
        symlink(&other.0, &s.dir).unwrap();
        assert!(Session::open(&root.0, &s.dir).is_none());
        assert!(s.take(NS, || panic!()).is_none());
        assert_eq!(fs::read_dir(&other.0).unwrap().count(), 1);
    }
}
