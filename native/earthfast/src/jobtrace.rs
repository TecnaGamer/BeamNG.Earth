//! Stage 0's opt-in job trace (tq384, server/jobtrace.py): one JSON line per event, in a file of its own per process
//! under the directory BNGE_JOBTRACE names. Off (nothing opened) the functions below return at once and nothing here
//! runs: no thread, no file, no buffer.
//!
//! The rules (FINAL.md section 3; the review of tq366's block trace):
//!   - a record never waits on the disk: emit() appends to an in-memory buffer (at most BUF_MAX bytes; past it the
//!     record is dropped and counted) and a writer thread of its own writes it out; a failed write turns the trace off
//!     for the process and nothing else happens;
//!   - bounded disk: each process's file stops at file_mb (one last "cap" line), and a process does not open a file
//!     when the directory already holds dir_mb of regular files;
//!   - multi-process safe: each process writes a new file of its own (create_new: never appended to, never through a
//!     symbolic link or onto a pipe or device; the run id, pid and start time in its name and in every line);
//!   - nothing private: a string value that holds a URL is cut to its host, one that holds a path to its last part,
//!     and every string is cut to STR_MAX printable characters; names are plain ([a-z0-9_], 1-24);
//!   - digests: a canonical BLAKE2s of a job's result (dicts and sets in sorted order, floats by their bits), and the
//!     bytes of the files it names hashed on the writer thread ("changed" when modified after the digest named them;
//!     the caller's thread makes no file system call). Session naming is masked in both (the VFS prefix "@V@", the
//!     session id "@S@", material names' "_<sid4>_<5 digits>" as "_xxxx_xxxxx"; tools/portcheck/session.py's
//!     norm_bytes): the same content built in two sessions has one digest. A shape (.cdae) is hashed unpacked; a JSON
//!     file's own references to files of the same session (prefix/name) are followed and hashed too (2 levels, 256
//!     files). Only regular files are read (no link, pipe or device: opened non-blocking, checked again once open).

use blake2::{Blake2s256, Digest};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyByteArray, PyBytes, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// The interface, by name (fast.py checks it with the VERSION counter: branches renumber the counter).
pub const JOBTRACE_ABI: i64 = 1;
const BUF_MAX: usize = 4 << 20; // bytes of records waiting for the writer; past it records are dropped
const WAKE_AT: usize = 256 << 10; // the writer woken early past this many waiting bytes
const TICK: Duration = Duration::from_millis(500);
const STR_MAX: usize = 96;
const MAX_FIELDS: usize = 40;
const MAX_LIST: usize = 32;
const MAX_MAP: usize = 48;
const MAX_KINDS: usize = 48;
const FILE_HASH_MAX: u64 = 32 << 20; // bytes of one named file hashed, read into memory to mask (a longer one: its
                                      // first part, "cut" counted)
const FILES_MAX: usize = 256; // files of one digest hashed, named and followed
const FOLLOW_DEPTH: usize = 2; // JSON references followed this deep
const LIST_MAX: usize = 64; // files listed by name in a "files" line
const DIGEST_DEPTH: usize = 24;
const DIGEST_NODES: usize = 2_000_000; // nodes of one result walked; past it the digest says so ("X")
const KEY_ARGS: usize = 8;

struct Pending {
    id: u64,
    t_named: i128,      // unix ns when the digest named them ("changed": modified after it)
    prefix: String,     // the VFS prefix they were named under
    out_dir: PathBuf,   // the folder that prefix stands for
    names: Vec<String>, // their paths under out_dir (Normal components only)
}

impl Pending {
    /// Its memory, as counted against BUF_MAX with the records (a slow writer cannot pile them up).
    fn cost(&self) -> usize {
        64 + self.prefix.len() + self.out_dir.as_os_str().len() + self.names.iter().map(|n| n.len() + 64).sum::<usize>()
    }
}

#[derive(Default)]
struct Shared {
    buf: Vec<u8>,
    pending: Vec<Pending>,
    pend_bytes: usize, // (pending's cost)
    dropped: u64,
    busy: bool, // (the writer holds a taken chunk not yet written)
}

struct Writer {
    on: AtomicBool,
    sh: Mutex<Shared>,
    wake: Condvar,
    drained: Condvar,
    run: String,
    seq: AtomicU64,
    digests: AtomicU64,
    written: AtomicU64,
}

static W: OnceLock<Arc<Writer>> = OnceLock::new();

fn live() -> Option<&'static Arc<Writer>> {
    W.get().filter(|w| w.on.load(Ordering::Relaxed))
}

fn now_us() -> u128 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_micros()).unwrap_or(0)
}

fn tid() -> u64 {
    // (Rust's own thread number: unique within the process, stable for the thread's life)
    let s = format!("{:?}", std::thread::current().id());
    s.chars().filter(|c| c.is_ascii_digit()).collect::<String>().parse().unwrap_or(0)
}

/// A field or kind name as written: 1-24 of a-z 0-9 _ (else None: the field is left out).
fn plain_name(k: &str) -> bool {
    !k.is_empty() && k.len() <= 24 && k.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

/// The host of a URL (no user, no path, no query): "a.example.org:8443"; "?" when it has odd characters.
pub fn host_of(url: &str) -> String {
    let rest = url.split_once("://").map(|(_, r)| r).unwrap_or(url);
    let end = rest.find(|c| c == '/' || c == '?' || c == '#').unwrap_or(rest.len());
    let auth = &rest[..end];
    let host = auth.rsplit_once('@').map(|(_, h)| h).unwrap_or(auth).to_ascii_lowercase();
    if host.is_empty()
        || host.len() > 80
        || !host.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b':' | b'[' | b']'))
    {
        return "?".into();
    }
    host
}

/// A string value as written: a URL's host, a path's last part, printable characters, at most STR_MAX.
pub fn clean_str(s: &str) -> String {
    let s = if s.contains("://") {
        return host_of(s);
    } else if let Some(i) = s.rfind(|c| c == '/' || c == '\\') {
        &s[i + 1..]
    } else {
        s
    };
    s.chars().filter(|c| !c.is_control()).take(STR_MAX).collect()
}

fn json_str(out: &mut String, s: &str) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn json_f64(out: &mut String, f: f64) {
    if f.is_finite() {
        let _ = write!(out, "{}", f);
    } else {
        out.push_str("null");
    }
}

/// A Python value as JSON under the rules above (scalars; lists, tuples and dicts of them, depth 2); anything else null.
fn json_val(out: &mut String, v: &Bound<'_, PyAny>, depth: usize) {
    if v.is_none() {
        out.push_str("null");
    } else if v.is_instance_of::<PyBool>() {
        out.push_str(if v.extract::<bool>().unwrap_or(false) { "true" } else { "false" });
    } else if v.is_instance_of::<PyInt>() {
        match v.extract::<i64>() {
            Ok(i) => {
                let _ = write!(out, "{}", i);
            }
            Err(_) => json_f64(out, v.extract::<f64>().unwrap_or(f64::NAN)),
        }
    } else if v.is_instance_of::<PyFloat>() {
        json_f64(out, v.extract::<f64>().unwrap_or(f64::NAN));
    } else if let Ok(s) = v.cast::<PyString>() {
        json_str(out, &clean_str(&s.to_string_lossy()));
    } else if depth < 2 && (v.is_instance_of::<PyList>() || v.is_instance_of::<PyTuple>()) {
        out.push('[');
        if let Ok(it) = v.try_iter() {
            for (i, x) in it.take(MAX_LIST).enumerate() {
                if i > 0 {
                    out.push(',');
                }
                match x {
                    Ok(x) => json_val(out, &x, depth + 1),
                    Err(_) => out.push_str("null"),
                }
            }
        }
        out.push(']');
    } else if let (true, Ok(d)) = (depth < 2, v.cast::<PyDict>()) {
        out.push('{');
        let mut n = 0;
        for (k, x) in d.iter() {
            if n >= MAX_MAP {
                break;
            }
            let Ok(ks) = k.cast::<PyString>() else { continue };
            let key = ks.to_string_lossy();
            if !plain_name(&key) {
                continue;
            }
            if n > 0 {
                out.push(',');
            }
            json_str(out, &key);
            out.push(':');
            json_val(out, &x, depth + 1);
            n += 1;
        }
        out.push('}');
    } else {
        out.push_str("null");
    }
}

fn head(w: &Writer, ev: &str) -> String {
    let mut s = String::with_capacity(256);
    let _ = write!(s, "{{\"t\":{},\"pid\":{},\"tid\":{},\"run\":", now_us(), std::process::id(), tid());
    json_str(&mut s, &w.run);
    let _ = write!(s, ",\"seq\":{},\"ev\":", w.seq.fetch_add(1, Ordering::Relaxed));
    json_str(&mut s, &clean_str(ev));
    s
}

fn fields(s: &mut String, d: Option<&Bound<'_, PyDict>>) {
    let Some(d) = d else { return };
    for (k, v) in d.iter().take(MAX_FIELDS) {
        let Ok(ks) = k.cast::<PyString>() else { continue };
        let key = ks.to_string_lossy();
        // (the header's own names stay the header's)
        if !plain_name(&key) || matches!(&*key, "t" | "pid" | "tid" | "run" | "seq" | "ev") {
            continue;
        }
        s.push(',');
        json_str(s, &key);
        s.push(':');
        json_val(s, &v, 0);
    }
}

impl Writer {
    fn push(&self, line: &[u8]) -> bool {
        let Ok(mut sh) = self.sh.lock() else { return false };
        if !self.on.load(Ordering::Relaxed) {
            return false;
        }
        if sh.buf.len() + sh.pend_bytes + line.len() > BUF_MAX {
            sh.dropped += 1;
            return false;
        }
        sh.buf.extend_from_slice(line);
        if sh.buf.len() > WAKE_AT {
            self.wake.notify_one();
        }
        true
    }

    fn stop(&self) {
        self.on.store(false, Ordering::Relaxed);
        if let Ok(mut sh) = self.sh.lock() {
            sh.buf = Vec::new();
            sh.pending = Vec::new();
            sh.pend_bytes = 0;
        }
        self.drained.notify_all();
    }
}

/// dir and its ancestors as they are on disk: dir (when there) a plain directory, not a symbolic link; an ancestor a
/// symbolic link only when root owns it (unix: macOS's /tmp, Silverblue's /home), never on Windows. A missing one is
/// passed (made after: checked again). What remains: another process swapping a folder for a link between this check
/// and the file's creation (std has no openat; the directory is the user's own choice in a developer's variable).
fn plain_dir_chain(dir: &Path) -> std::io::Result<()> {
    for a in dir.ancestors() {
        if a.as_os_str().is_empty() {
            continue;
        }
        let m = match fs::symlink_metadata(a) {
            Ok(m) => m,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e),
        };
        if m.file_type().is_symlink() {
            #[cfg(unix)]
            let root_link = {
                use std::os::unix::fs::MetadataExt;
                a != dir && m.uid() == 0
            };
            #[cfg(not(unix))]
            let root_link = false;
            if !root_link {
                return Err(std::io::Error::other("a symbolic link in the trace directory's path"));
            }
        } else if a == dir && !m.is_dir() {
            return Err(std::io::Error::other("not a plain directory"));
        }
    }
    Ok(())
}

/// The new file of this process under dir (made when missing), or an error: dir not a plain directory (a symbolic
/// link to one, or under a link that is not root's: plain_dir_chain), its regular files past dir_max bytes already,
/// or the name taken. dir is taken by its components (a trailing separator dropped: "/x/link/" is "/x/link").
fn open_file(dir: &Path, run: &str, dir_max: u64) -> std::io::Result<File> {
    let dir: PathBuf = dir.components().collect();
    let dir = dir.as_path();
    plain_dir_chain(dir)?;
    fs::create_dir_all(dir)?;
    plain_dir_chain(dir)?;
    if !fs::symlink_metadata(dir)?.is_dir() {
        return Err(std::io::Error::other("not a plain directory"));
    }
    let mut total = 0u64;
    for e in fs::read_dir(dir)?.flatten() {
        if let Ok(m) = e.metadata() {
            if m.is_file() {
                total += m.len();
            }
        }
    }
    if total >= dir_max {
        return Err(std::io::Error::other("trace directory full"));
    }
    let safe: String = run.chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-').take(40).collect();
    let name = format!("jt-{}-{}-{}.jsonl", safe, std::process::id(), now_us());
    OpenOptions::new().write(true).create_new(true).open(dir.join(name))
}

/// Session naming masked (the module's doc): the VFS prefix, the session id (prefix's last part, when it has the
/// session id's form: "%Y%m%d-%H%M%S-" and 4 hex digits) and its material names' "_<sid4>_<5 digits>".
struct Mask {
    prefix: Vec<u8>,
    sid: Option<Vec<u8>>,
    mat: Option<Vec<u8>>, // "_<sid4>_"
}

fn is_sid(s: &[u8]) -> bool {
    s.len() == 20
        && s.iter().enumerate().all(|(i, c)| match i {
            8 | 15 => *c == b'-',
            16..=19 => c.is_ascii_digit() || (b'a'..=b'f').contains(c),
            _ => c.is_ascii_digit(),
        })
}

fn find(hay: &[u8], needle: &[u8], from: usize) -> Option<usize> {
    if needle.is_empty() || hay.len() < needle.len() {
        return None;
    }
    (from..=hay.len() - needle.len()).find(|&i| hay[i] == needle[0] && &hay[i..i + needle.len()] == needle)
}

fn replace_all(hay: &[u8], needle: &[u8], with: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(hay.len());
    let mut at = 0;
    while let Some(i) = find(hay, needle, at) {
        out.extend_from_slice(&hay[at..i]);
        out.extend_from_slice(with);
        at = i + needle.len();
    }
    out.extend_from_slice(&hay[at..]);
    out
}

impl Mask {
    fn new(prefix: &str) -> Mask {
        let prefix = prefix.trim_end_matches('/');
        let last = prefix.rsplit('/').next().unwrap_or("").as_bytes();
        let sid = if is_sid(last) { Some(last.to_vec()) } else { None };
        let mat = sid.as_ref().map(|s| {
            let mut m = b"_".to_vec();
            m.extend_from_slice(&s[16..20]);
            m.push(b'_');
            m
        });
        Mask { prefix: prefix.as_bytes().to_vec(), sid, mat }
    }

    fn apply(&self, data: &[u8]) -> Vec<u8> {
        let mut out = if self.prefix.is_empty() { data.to_vec() } else { replace_all(data, &self.prefix, b"@V@") };
        if let Some(sid) = &self.sid {
            if find(&out, sid, 0).is_some() {
                out = replace_all(&out, sid, b"@S@");
            }
        }
        if let Some(m) = &self.mat {
            let mut at = 0;
            while let Some(i) = find(&out, m, at) {
                let d = i + m.len();
                if d + 5 <= out.len() && out[d..d + 5].iter().all(|c| c.is_ascii_digit()) {
                    out[i..d + 5].copy_from_slice(b"_xxxx_xxxxx");
                    at = d + 5;
                } else {
                    at = i + 1;
                }
            }
        }
        out
    }
}

/// A name under the prefix as a file of out_dir is named: Normal components only, at most 300 bytes.
fn under_name(rest: &str) -> Option<&str> {
    let rest = rest.trim_start_matches('/');
    if rest.is_empty() || rest.len() > 300 {
        return None;
    }
    if !Path::new(rest).components().all(|c| matches!(c, Component::Normal(_))) {
        return None;
    }
    Some(rest)
}

/// The names a JSON file refers to as "<prefix>/<name>" (a name with no separator, ended by '"').
fn json_refs(data: &[u8], prefix: &str) -> Vec<String> {
    let mut needle = prefix.trim_end_matches('/').as_bytes().to_vec();
    needle.push(b'/');
    let mut out = Vec::new();
    let mut at = 0;
    while let Some(i) = find(data, &needle, at) {
        let st = i + needle.len();
        at = st;
        let Some(len) = data[st..].iter().take(301).position(|c| *c == b'"') else { continue };
        let name = &data[st..st + len];
        if name.iter().any(|c| *c == b'/' || *c == b'\\') {
            continue;
        }
        if let Some(n) = std::str::from_utf8(name).ok().and_then(under_name) {
            out.push(n.to_string());
        }
    }
    out
}

enum FileRead {
    Missing,
    Odd,
    Data(Vec<u8>, u64, i128, bool), // (bytes, size, mtime, cut)
}

/// A regular file's first FILE_HASH_MAX bytes; never a link, a pipe or a device (looked at before, opened
/// non-blocking so a FIFO swapped in meanwhile cannot park the writer, checked again once open).
fn read_regular(path: &Path) -> FileRead {
    let Ok(m) = fs::symlink_metadata(path) else { return FileRead::Missing };
    if !m.file_type().is_file() {
        return FileRead::Odd;
    }
    let mut o = OpenOptions::new();
    o.read(true);
    #[cfg(all(target_os = "linux", any(target_arch = "x86_64", target_arch = "aarch64")))]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.custom_flags(0o4000); // O_NONBLOCK
    }
    #[cfg(target_os = "macos")]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.custom_flags(0x4); // O_NONBLOCK
    }
    let Ok(f) = o.open(path) else { return FileRead::Missing };
    let Ok(m) = f.metadata() else { return FileRead::Missing };
    if !m.is_file() {
        return FileRead::Odd;
    }
    let mut v = Vec::with_capacity(m.len().min(FILE_HASH_MAX) as usize);
    if f.take(FILE_HASH_MAX + 1).read_to_end(&mut v).is_err() {
        return FileRead::Missing;
    }
    let cut = v.len() as u64 > FILE_HASH_MAX;
    v.truncate(FILE_HASH_MAX as usize);
    FileRead::Data(v, m.len(), mtime_of(&m), cut)
}

fn hash_files(p: &Pending) -> String {
    let mask = Mask::new(&p.prefix);
    let (mut changed, mut missing, mut cut, mut odd, mut followed) = (0u32, 0u32, 0u32, 0u32, 0u32);
    let mut seen: std::collections::BTreeSet<String> = p.names.iter().cloned().collect();
    let mut queue: Vec<(String, usize)> = seen.iter().map(|n| (n.clone(), 0)).collect();
    let mut got: Vec<(Vec<u8>, u8, [u8; 32], u64)> = Vec::new(); // (masked name, status, hash, size)
    let mut i = 0;
    while i < queue.len() {
        let (name, depth) = queue[i].clone();
        i += 1;
        let mname = mask.apply(name.as_bytes());
        match read_regular(&p.out_dir.join(&name)) {
            FileRead::Missing => {
                missing += 1;
                got.push((mname, b'-', [0; 32], 0));
            }
            FileRead::Odd => {
                odd += 1;
                got.push((mname, b'?', [0; 32], 0));
            }
            FileRead::Data(data, size, mtime, c) => {
                if mtime > p.t_named {
                    changed += 1;
                }
                if c {
                    cut += 1;
                }
                let lower = name.to_ascii_lowercase();
                if lower.ends_with(".json") && depth < FOLLOW_DEPTH {
                    for r in json_refs(&data, &p.prefix) {
                        if seen.len() < FILES_MAX && seen.insert(r.clone()) {
                            followed += 1;
                            queue.push((r, depth + 1));
                        }
                    }
                }
                let body = if lower.ends_with(".cdae") {
                    match crate::cdaez::plain(&data) {
                        Ok(b) => mask.apply(&b),
                        Err(_) => mask.apply(&data),
                    }
                } else {
                    mask.apply(&data)
                };
                let mut a = [0u8; 32];
                a.copy_from_slice(&Blake2s256::digest(&body));
                got.push((mname, b'f', a, size));
            }
        }
    }
    got.sort();
    let mut all = Blake2s256::new();
    for (n, st, h, _) in &got {
        all.update((n.len() as u64).to_le_bytes());
        all.update(n);
        all.update([*st]);
        all.update(h);
    }
    let d = all.finalize();
    let mut line = format!(
        ",\"dg\":{},\"h\":\"{}\",\"n\":{},\"named\":{},\"followed\":{},\"changed\":{},\"missing\":{},\"cut\":{},\"odd\":{},\"list\":[",
        p.id,
        hex16(&d),
        got.len(),
        p.names.len(),
        followed,
        changed,
        missing,
        cut,
        odd
    );
    for (k, (n, st, h, size)) in got.iter().take(LIST_MAX).enumerate() {
        if k > 0 {
            line.push(',');
        }
        line.push('[');
        json_str(&mut line, &clean_str(&String::from_utf8_lossy(n)));
        line.push(',');
        let h8 = if *st == b'f' { h.iter().take(4).map(|b| format!("{:02x}", b)).collect() } else { (*st as char).to_string() };
        json_str(&mut line, &h8);
        let _ = write!(line, ",{}]", size);
    }
    line.push_str("]}\n");
    line
}

fn mtime_of(m: &fs::Metadata) -> i128 {
    m.modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos() as i128)
        .unwrap_or(-1)
}

fn hex16(d: &[u8]) -> String {
    d.iter().take(8).map(|b| format!("{:02x}", b)).collect()
}

fn writer_loop(w: Arc<Writer>, dir: PathBuf, file_max: u64, dir_max: u64, header: Vec<u8>) {
    let mut f = match open_file(&dir, &w.run, dir_max) {
        Ok(f) => f,
        Err(_) => return w.stop(),
    };
    let mut written = 0u64;
    let mut reported_drops = 0u64;
    let mut first = Some(header);
    loop {
        let (mut chunk, pending, dropped) = {
            let Ok(mut sh) = w.sh.lock() else { return w.stop() };
            sh.busy = false;
            if sh.buf.is_empty() && sh.pending.is_empty() && first.is_none() {
                w.drained.notify_all();
                sh = match w.wake.wait_timeout(sh, TICK) {
                    Ok((g, _)) => g,
                    Err(_) => return w.stop(),
                };
            }
            sh.busy = !(sh.buf.is_empty() && sh.pending.is_empty());
            sh.pend_bytes = 0;
            (std::mem::take(&mut sh.buf), std::mem::take(&mut sh.pending), sh.dropped)
        };
        if let Some(h) = first.take() {
            let mut c = h;
            c.extend_from_slice(&chunk);
            chunk = c;
        }
        for p in &pending {
            let mut line = head(&w, "files");
            line.push_str(&hash_files(p));
            chunk.extend_from_slice(line.as_bytes());
        }
        if dropped > reported_drops {
            let mut line = head(&w, "dropped");
            let _ = writeln!(line, ",\"n\":{}}}", dropped);
            chunk.extend_from_slice(line.as_bytes());
            reported_drops = dropped;
        }
        if chunk.is_empty() {
            continue;
        }
        if written + chunk.len() as u64 > file_max {
            let mut line = head(&w, "cap");
            let _ = writeln!(line, ",\"bytes\":{}}}", written);
            let _ = f.write_all(line.as_bytes());
            return w.stop();
        }
        if f.write_all(&chunk).is_err() {
            return w.stop();
        }
        written += chunk.len() as u64;
        w.written.store(written, Ordering::Relaxed);
    }
}

/// Start this process's trace: its writer thread and file under dir (absolute, no ".."), every line with run. False
/// (and nothing started) when dir is not acceptable or the thread cannot start; a second call returns whether the
/// first one's trace is still on. header: the first line's fields ("open"). The file is made on the writer thread.
#[pyfunction]
#[pyo3(signature = (dir, run, header=None, file_mb=64, dir_mb=1024))]
pub fn jobtrace_open(dir: &str, run: &str, header: Option<&Bound<'_, PyDict>>, file_mb: u64, dir_mb: u64) -> bool {
    if let Some(w) = W.get() {
        return w.on.load(Ordering::Relaxed);
    }
    let p = PathBuf::from(dir);
    if dir.len() > 4000 || !p.is_absolute() || p.components().any(|c| matches!(c, Component::ParentDir)) {
        return false;
    }
    let w = Arc::new(Writer {
        on: AtomicBool::new(true),
        sh: Mutex::new(Shared::default()),
        wake: Condvar::new(),
        drained: Condvar::new(),
        run: clean_str(run),
        seq: AtomicU64::new(0),
        digests: AtomicU64::new(0),
        written: AtomicU64::new(0),
    });
    if W.set(w.clone()).is_err() {
        return W.get().map(|w| w.on.load(Ordering::Relaxed)).unwrap_or(false);
    }
    let mut line = head(&w, "open");
    fields(&mut line, header);
    line.push_str("}\n");
    let (fmax, dmax) = (file_mb.max(1) << 20, dir_mb.max(1) << 20);
    let w2 = w.clone();
    let started = std::thread::Builder::new()
        .name("bnge-jobtrace".into())
        .spawn(move || writer_loop(w2, p, fmax, dmax, line.into_bytes()));
    if started.is_err() {
        w.stop();
        return false;
    }
    true
}

/// One record: ev and fields (a dict of plain names; values under the rules above). False when the trace is off or
/// the record was dropped. Never raises.
#[pyfunction]
#[pyo3(signature = (ev, fields=None))]
pub fn jobtrace_emit(ev: &str, fields: Option<&Bound<'_, PyDict>>) -> bool {
    let Some(w) = live() else { return false };
    let mut line = head(w, ev);
    self::fields(&mut line, fields);
    line.push_str("}\n");
    w.push(line.as_bytes())
}

/// A job's arguments as a short key for matching its records: the int and short plain string arguments among the
/// first KEY_ARGS ("3,18,1201,-77"), tuples of ints joined by ":"; floats (positions) and anything else as "~".
#[pyfunction]
pub fn jobtrace_key(args: &Bound<'_, PyTuple>) -> String {
    let mut out = String::new();
    for (i, a) in args.iter().take(KEY_ARGS).enumerate() {
        if i > 0 {
            out.push(',');
        }
        key_part(&mut out, &a, true);
    }
    out
}

fn key_part(out: &mut String, a: &Bound<'_, PyAny>, nest: bool) {
    if a.is_instance_of::<PyInt>() && !a.is_instance_of::<PyBool>() {
        match a.extract::<i64>() {
            Ok(i) => {
                let _ = write!(out, "{}", i);
            }
            Err(_) => out.push('~'),
        }
    } else if let Ok(s) = a.cast::<PyString>() {
        let s = s.to_string_lossy();
        if !s.is_empty() && s.len() <= 40 && s.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-')) {
            out.push_str(&s);
        } else {
            out.push('~');
        }
    } else if let (true, Ok(t)) = (nest, a.cast::<PyTuple>()) {
        for (j, x) in t.iter().take(KEY_ARGS).enumerate() {
            if j > 0 {
                out.push(':');
            }
            key_part(out, &x, false);
        }
    } else {
        out.push('~');
    }
}

struct Walk<'a> {
    skip: &'a [String],
    prefix: Option<&'a str>,
    out_dir: Option<&'a Path>,
    mask: Option<Mask>,
    files: std::collections::BTreeSet<String>,
    nodes: usize,
}

impl Walk<'_> {
    fn node(&mut self, v: &Bound<'_, PyAny>, depth: usize) -> [u8; 32] {
        let mut h = Blake2s256::new();
        self.nodes += 1;
        if self.nodes > DIGEST_NODES || depth > DIGEST_DEPTH {
            h.update(b"X");
        } else if v.is_none() {
            h.update(b"N");
        } else if v.is_instance_of::<PyBool>() {
            h.update([b'B', v.extract::<bool>().unwrap_or(false) as u8]);
        } else if v.is_instance_of::<PyInt>() {
            match v.extract::<i64>() {
                Ok(i) => {
                    h.update(b"I");
                    h.update(i.to_le_bytes());
                }
                Err(_) => {
                    h.update(b"J");
                    h.update(v.str().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default().as_bytes());
                }
            }
        } else if v.is_instance_of::<PyFloat>() {
            h.update(b"F");
            h.update(v.extract::<f64>().unwrap_or(f64::NAN).to_bits().to_le_bytes());
        } else if let Ok(s) = v.cast::<PyString>() {
            let s = s.to_string_lossy();
            self.note_file(&s);
            h.update(b"S");
            match &self.mask {
                Some(m) => {
                    let b = m.apply(s.as_bytes());
                    h.update((b.len() as u64).to_le_bytes());
                    h.update(&b);
                }
                None => {
                    h.update((s.len() as u64).to_le_bytes());
                    h.update(s.as_bytes());
                }
            }
        } else if let Ok(b) = v.cast::<PyBytes>() {
            h.update(b"Y");
            h.update(b.as_bytes());
        } else if let Ok(b) = v.cast::<PyByteArray>() {
            h.update(b"Y");
            h.update(b.to_vec());
        } else if v.is_instance_of::<PyList>() || v.is_instance_of::<PyTuple>() {
            h.update(b"L");
            if let Ok(it) = v.try_iter() {
                for x in it.flatten() {
                    h.update(self.node(&x, depth + 1));
                }
            }
        } else if let Ok(d) = v.cast::<PyDict>() {
            let mut kv: Vec<([u8; 32], [u8; 32])> = Vec::with_capacity(d.len());
            for (k, x) in d.iter() {
                if let Ok(ks) = k.cast::<PyString>() {
                    if self.skip.iter().any(|s| ks.to_string_lossy() == s.as_str()) {
                        continue;
                    }
                }
                kv.push((self.node(&k, depth + 1), self.node(&x, depth + 1)));
            }
            kv.sort();
            h.update(b"D");
            for (k, x) in kv {
                h.update(k);
                h.update(x);
            }
        } else if v.is_instance_of::<PySet>() || v.is_instance_of::<PyFrozenSet>() {
            let mut el: Vec<[u8; 32]> = Vec::new();
            if let Ok(it) = v.try_iter() {
                for x in it.flatten() {
                    el.push(self.node(&x, depth + 1));
                }
            }
            el.sort();
            h.update(b"E");
            for x in el {
                h.update(x);
            }
        } else if let (Ok(dt), Ok(sh), Ok(tb)) = (v.getattr("dtype"), v.getattr("shape"), v.call_method0("tobytes")) {
            // (a numpy array: its dtype, shape and bytes in C order)
            h.update(b"A");
            h.update(dt.str().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default().as_bytes());
            h.update(self.node(&sh, depth + 1));
            if let Ok(b) = tb.cast::<PyBytes>() {
                h.update(b.as_bytes());
            }
        } else {
            h.update(b"O");
            if let Ok(t) = v.get_type().name() {
                h.update(t.to_string_lossy().as_bytes());
            }
        }
        let mut a = [0u8; 32];
        a.copy_from_slice(&h.finalize());
        a
    }

    /// A string naming a file of the session (under prefix): its name kept for the writer (no file system call
    /// here: the caller holds the GIL).
    fn note_file(&mut self, s: &str) {
        let (Some(pre), Some(_)) = (self.prefix, self.out_dir) else { return };
        let Some(rest) = s.strip_prefix(pre) else { return };
        if self.files.len() >= FILES_MAX {
            return;
        }
        if let Some(n) = under_name(rest) {
            if !self.files.contains(n) {
                self.files.insert(n.to_string());
            }
        }
    }
}

/// A job result's digest: (16 hex digits of the canonical BLAKE2s of obj, dict keys in skip left out at every level;
/// the digest id; how many files it names) or None when the trace is off. A string under vfs_prefix names the file of
/// out_dir at the same relative path: those files' bytes are hashed on the writer thread, in a "files" line of the same
/// id (dg). Never raises.
#[pyfunction]
#[pyo3(signature = (obj, skip=Vec::new(), vfs_prefix=None, out_dir=None))]
pub fn jobtrace_digest(obj: &Bound<'_, PyAny>, skip: Vec<String>, vfs_prefix: Option<String>, out_dir: Option<String>)
    -> Option<(String, u64, usize)> {
    let w = live()?;
    let dir = out_dir.as_deref().map(Path::new);
    let prefix = vfs_prefix.as_deref().map(|p| p.trim_end_matches('/')).filter(|p| !p.is_empty());
    let mut walk = Walk { skip: &skip, prefix, out_dir: dir, mask: prefix.map(Mask::new),
                          files: std::collections::BTreeSet::new(), nodes: 0 };
    let d = walk.node(obj, 0);
    let id = w.digests.fetch_add(1, Ordering::Relaxed);
    let n = walk.files.len();
    if let (true, Some(pre), Some(od)) = (n > 0, prefix, dir) {
        let p = Pending { id, t_named: SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as i128)
                              .unwrap_or(0),
                          prefix: pre.to_string(), out_dir: od.to_path_buf(), names: walk.files.into_iter().collect() };
        let cost = p.cost();
        if let Ok(mut sh) = w.sh.lock() {
            if sh.buf.len() + sh.pend_bytes + cost <= BUF_MAX {
                sh.pend_bytes += cost;
                sh.pending.push(p);
            } else {
                sh.dropped += 1;
            }
        }
    }
    Some((hex16(&d), id, n))
}

struct Frame {
    t0: Instant,
    waits: BTreeMap<String, (f64, u32)>,
}

thread_local! {
    static FRAMES: RefCell<Vec<Frame>> = const { RefCell::new(Vec::new()) };
}

/// Open a frame on this thread (a job or a plan): the waits noted on the thread until its end are summed into it.
/// Returns its token (the depth below it); -1 when the trace is off.
#[pyfunction]
pub fn jobtrace_frame_begin() -> i64 {
    if live().is_none() {
        return -1;
    }
    FRAMES.with(|f| {
        let mut f = f.borrow_mut();
        f.push(Frame { t0: Instant::now(), waits: BTreeMap::new() });
        f.len() as i64 - 1
    })
}

/// A wait of this thread: secs added under kind to every open frame of the thread.
#[pyfunction]
pub fn jobtrace_wait(kind: &str, secs: f64) {
    if live().is_none() || !plain_name(kind) || !secs.is_finite() {
        return;
    }
    FRAMES.with(|f| {
        for fr in f.borrow_mut().iter_mut() {
            if fr.waits.len() < MAX_KINDS || fr.waits.contains_key(kind) {
                let e = fr.waits.entry(kind.to_string()).or_insert((0.0, 0));
                e.0 += secs.max(0.0);
                e.1 += 1;
            }
        }
    });
}

/// End the frame of token (and any left open above it): one ev record with fields, its "wall" (s) and "waits"
/// ({kind: [s, n]}). False when there was no such frame or the trace is off.
#[pyfunction]
#[pyo3(signature = (token, ev, fields=None))]
pub fn jobtrace_frame_end(token: i64, ev: &str, fields: Option<&Bound<'_, PyDict>>) -> bool {
    if token < 0 {
        return false;
    }
    let fr = FRAMES.with(|f| {
        let mut f = f.borrow_mut();
        if (token as usize) >= f.len() {
            return None;
        }
        let top = f.drain(token as usize..).next();
        top
    });
    let (Some(fr), Some(w)) = (fr, live()) else { return false };
    let mut line = head(w, ev);
    self::fields(&mut line, fields);
    line.push_str(",\"wall\":");
    json_f64(&mut line, (fr.t0.elapsed().as_secs_f64() * 1e4).round() / 1e4);
    line.push_str(",\"waits\":{");
    for (i, (k, (s, n))) in fr.waits.iter().enumerate() {
        if i > 0 {
            line.push(',');
        }
        json_str(&mut line, k);
        line.push_str(":[");
        json_f64(&mut line, (*s * 1e4).round() / 1e4);
        let _ = write!(line, ",{}]", n);
    }
    line.push_str("}}\n");
    w.push(line.as_bytes())
}

/// Wait up to timeout_ms for the records so far to reach the file (the process's exit). False when the trace is off.
#[pyfunction]
pub fn jobtrace_flush(py: Python<'_>, timeout_ms: u64) -> bool {
    let Some(w) = live() else { return false };
    py.detach(|| {
        let end = Instant::now() + Duration::from_millis(timeout_ms);
        let Ok(mut sh) = w.sh.lock() else { return false };
        while !(sh.buf.is_empty() && sh.pending.is_empty() && !sh.busy) && w.on.load(Ordering::Relaxed) {
            w.wake.notify_one();
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            sh = match w.drained.wait_timeout(sh, left.min(TICK)) {
                Ok((g, _)) => g,
                Err(_) => return false,
            };
        }
        true
    })
}

/// (on, bytes written, records dropped)
#[pyfunction]
pub fn jobtrace_stats() -> (bool, u64, u64) {
    match W.get() {
        None => (false, 0, 0),
        Some(w) => (w.on.load(Ordering::Relaxed), w.written.load(Ordering::Relaxed),
                    w.sh.lock().map(|s| s.dropped).unwrap_or(0)),
    }
}

/// A URL's host as the records write it (server/jobtrace.py's per-host request records).
#[pyfunction]
#[pyo3(name = "jobtrace_host")]
pub fn jobtrace_host_py(url: &str) -> String {
    host_of(url)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("JOBTRACE_ABI", JOBTRACE_ABI)?;
    m.add_function(wrap_pyfunction!(jobtrace_open, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_emit, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_key, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_digest, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_frame_begin, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_wait, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_frame_end, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_flush, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_stats, m)?)?;
    m.add_function(wrap_pyfunction!(jobtrace_host_py, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hosts_only() {
        assert_eq!(host_of("https://user:tok@A.Example.org:8443/x?key=secret"), "a.example.org:8443");
        assert_eq!(host_of("http://h.org?k=1"), "h.org");
        assert_eq!(host_of("https://bad host/x"), "?");
        assert_eq!(clean_str("https://h.org/p?token=abc"), "h.org");
        assert_eq!(clean_str("/home/someone/.cache/x/cell_1_2.lock"), "cell_1_2.lock");
        assert_eq!(clean_str("C:\\Users\\someone\\a.json"), "a.json");
        assert_eq!(clean_str(&"x".repeat(500)).len(), STR_MAX);
    }

    #[test]
    fn names() {
        assert!(plain_name("slot") && plain_name("dem_range") && !plain_name("Bad") && !plain_name("a-b"));
        assert!(!plain_name("") && !plain_name(&"a".repeat(25)));
    }

    #[test]
    fn json_escapes() {
        let mut s = String::new();
        json_str(&mut s, "a\"b\\c\n");
        assert_eq!(s, "\"a\\\"b\\\\c\\u000a\"");
        let mut f = String::new();
        json_f64(&mut f, f64::NAN);
        assert_eq!(f, "null");
    }

    #[test]
    fn new_file_never_follows_or_appends() {
        let d = std::env::temp_dir().join(format!("jt-test-{}-{}", std::process::id(), now_us()));
        let f = open_file(&d, "r1", 1 << 20).expect("opened");
        drop(f);
        // a full directory refuses a new file
        fs::write(d.join("big.jsonl"), vec![b'x'; 2048]).unwrap();
        assert!(open_file(&d, "r1", 1024).is_err());
        // a symbolic link in place of the directory is refused (unix)
        #[cfg(unix)]
        {
            let l = d.with_extension("link");
            std::os::unix::fs::symlink(&d, &l).unwrap();
            assert!(open_file(&l, "r1", 1 << 30).is_err());
            let _ = fs::remove_file(&l);
        }
        let _ = fs::remove_dir_all(&d);
    }

    fn scratch(tag: &str) -> PathBuf {
        // (under the build's own target folder: not /tmp, which is RAM on the PC)
        let d = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("target").join(format!("jt-{}-{}-{}", tag,
                                                                                      std::process::id(), now_us()));
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[cfg(unix)]
    #[test]
    fn symlinked_ancestor_and_trailing_slash_refused() {
        let d = scratch("anc");
        let real = d.join("real");
        fs::create_dir_all(&real).unwrap();
        let l = d.join("link");
        std::os::unix::fs::symlink(&real, &l).unwrap();
        assert!(open_file(&l.join("sub"), "r1", 1 << 30).is_err(), "a user's link as an ancestor");
        assert!(open_file(Path::new(&format!("{}/", l.display())), "r1", 1 << 30).is_err(), "trailing slash");
        assert!(!real.join("sub").exists(), "nothing made through the link");
        assert!(open_file(&d.join("plain").join("sub"), "r1", 1 << 30).is_ok());
        let _ = fs::remove_dir_all(&d);
    }

    #[cfg(unix)]
    #[test]
    fn fifo_and_links_are_odd() {
        let d = scratch("odd");
        fs::write(d.join("a.json"), b"x").unwrap();
        std::os::unix::fs::symlink(d.join("a.json"), d.join("l.json")).unwrap();
        let ok = std::process::Command::new("mkfifo").arg(d.join("p.json")).status().map(|s| s.success());
        assert!(matches!(read_regular(&d.join("a.json")), FileRead::Data(..)));
        assert!(matches!(read_regular(&d.join("l.json")), FileRead::Odd));
        assert!(matches!(read_regular(&d.join("none.json")), FileRead::Missing));
        if matches!(ok, Ok(true)) {
            assert!(matches!(read_regular(&d.join("p.json")), FileRead::Odd), "a pipe is never opened");
        }
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn session_naming_masked() {
        let m = Mask::new("/temp/beamngEarth/20261207-214410-ab12");
        let a = m.apply(b"{\"f\":\"/temp/beamngEarth/20261207-214410-ab12/t_1.cdae\",\"m\":\"bngEarthRoad_ab12_00042\"}");
        let n = Mask::new("/temp/beamngEarth/20261208-090000-cd34");
        let b = n.apply(b"{\"f\":\"/temp/beamngEarth/20261208-090000-cd34/t_1.cdae\",\"m\":\"bngEarthRoad_cd34_00077\"}");
        assert_eq!(a, b);
        assert_eq!(String::from_utf8(a).unwrap(), "{\"f\":\"@V@/t_1.cdae\",\"m\":\"bngEarthRoad_xxxx_xxxxx\"}");
        assert_eq!(Mask::new("/x/notasid").apply(b"/x/notasid/a 20261207-214410-ab12"), b"@V@/a 20261207-214410-ab12");
    }

    #[test]
    fn json_references_followed_names_only() {
        let pre = "/temp/beamngEarth/20261207-214410-ab12";
        let j = format!("{{\"a\":\"{p}/m_1.cdae\",\"b\":\"{p}/../x\",\"c\":\"{p}/d/e.dae\",\"d\":\"{p}/n.json\"}}", p = pre);
        assert_eq!(json_refs(j.as_bytes(), pre), vec!["m_1.cdae".to_string(), "n.json".to_string()]);
    }

    #[test]
    fn digests_hash_masked_files_and_follow() {
        let d = scratch("dg");
        let pre = "/temp/beamngEarth/20261207-214410-ab12";
        fs::write(d.join("c.json"), format!("{{\"mesh\":\"{}/m.cdae\"}}", pre)).unwrap();
        fs::write(d.join("m.cdae"), b"plain-not-a-shape bngEarthRoad_ab12_00001").unwrap();
        let p = Pending { id: 7, t_named: i128::MAX, prefix: pre.into(), out_dir: d.clone(), names: vec!["c.json".into()] };
        let one = hash_files(&p);
        assert!(one.contains("\"named\":1,\"followed\":1"), "{}", one);
        assert!(one.contains("\"odd\":0") && one.contains("\"missing\":0") && one.contains("\"changed\":0"), "{}", one);
        // (the same content in another session: one hash)
        let pre2 = "/temp/beamngEarth/20261208-090000-cd34";
        let d2 = scratch("dg2");
        fs::write(d2.join("c.json"), format!("{{\"mesh\":\"{}/m.cdae\"}}", pre2)).unwrap();
        fs::write(d2.join("m.cdae"), b"plain-not-a-shape bngEarthRoad_cd34_00009").unwrap();
        let p2 = Pending { id: 7, t_named: i128::MAX, prefix: pre2.into(), out_dir: d2.clone(), names: vec!["c.json".into()] };
        assert_eq!(one, hash_files(&p2));
        fs::write(d2.join("m.cdae"), b"other geometry").unwrap();
        assert_ne!(one, hash_files(&p2), "a changed referenced mesh changes the hash");
        let _ = fs::remove_dir_all(&d);
        let _ = fs::remove_dir_all(&d2);
    }
}
