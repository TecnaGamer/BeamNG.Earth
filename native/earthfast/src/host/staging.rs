//! Temporary files stay on the game's filesystem, outside its watched user directory.
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, SystemTime};

use pyo3::exceptions::{PyFileNotFoundError, PyPermissionError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyString};
use sha2::{Digest, Sha256};

static MADE: LazyLock<Mutex<BTreeSet<PathBuf>>> = LazyLock::new(Default::default);
static REMADE: LazyLock<Mutex<BTreeSet<PathBuf>>> = LazyLock::new(Default::default);
static SERIAL: AtomicU64 = AtomicU64::new(0);

fn directory(path: &Path) -> Option<PathBuf> {
    // Python used the last /temp/ component and a case-sensitive comparison on Windows.
    let temp = path
        .ancestors()
        .skip(1)
        .find(|p| p.file_name().is_some_and(|n| n == "temp"))?;
    Some(temp.parent()?.parent()?.join("beamngEarth_staging"))
}

fn tmp_for(path: &Path, absolute: &Path, tid: u64) -> PathBuf {
    if let Some(dir) = directory(absolute) {
        let mut made = MADE.lock().unwrap();
        if made.contains(&dir) || (fs::create_dir_all(&dir).is_ok() && sweep(&dir).is_ok()) {
            made.insert(dir.clone());
            let mut name = std::ffi::OsString::from(format!(
                "{}_{tid}_{}_",
                std::process::id(),
                SERIAL.fetch_add(1, Ordering::Relaxed)
            ));
            name.push(path.file_name().unwrap_or_default());
            name.push(".tmp");
            return dir.join(name);
        }
    }
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(".tmp");
    PathBuf::from(tmp)
}

fn sweep(dir: &Path) -> io::Result<()> {
    let now = SystemTime::now();
    for entry in dir.read_dir()?.flatten() {
        let path = entry.path();
        if path.extension().is_some_and(|ext| ext == "tmp")
            && path
                .metadata()
                .and_then(|m| m.modified())
                .ok()
                .and_then(|t| now.duration_since(t).ok())
                .is_some_and(|age| age > Duration::from_secs(3600))
        {
            let _ = fs::remove_file(path);
        }
    }
    Ok(())
}

#[pyfunction]
fn staging_dir<'py>(py: Python<'py>, absolute: PathBuf) -> PyResult<Option<Bound<'py, PyString>>> {
    Ok(directory(&absolute)
        .map(|p| p.as_os_str().into_pyobject(py))
        .transpose()?)
}

#[pyfunction]
fn staging_tmp<'py>(
    py: Python<'py>,
    path: PathBuf,
    absolute: PathBuf,
    tid: u64,
) -> PyResult<Bound<'py, PyString>> {
    Ok(py
        .detach(|| tmp_for(&path, &absolute, tid))
        .as_os_str()
        .into_pyobject(py)?)
}

#[pyfunction]
fn staging_warm(py: Python<'_>, path: PathBuf) {
    py.detach(|| {
        if let Ok(mut f) = fs::File::open(path) {
            let _ = io::copy(&mut f, &mut io::sink());
        }
    });
}

fn rename_once(
    py: Python<'_>,
    tmp: &Bound<'_, PyAny>,
    path: &Bound<'_, PyAny>,
    rename: &Bound<'_, PyAny>,
    log: &Bound<'_, PyAny>,
) -> PyResult<()> {
    match rename.call1((tmp, path)) {
        Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => {
            let src: PathBuf = tmp.extract()?;
            let dst: PathBuf = path.extract()?;
            if !src.exists() {
                return Err(e);
            }
            let parent = dst.parent().unwrap_or(Path::new(""));
            fs::create_dir_all(parent)?;
            if REMADE.lock().unwrap().insert(parent.to_path_buf()) {
                log.call_method1(
                    "warning",
                    (
                        "folder %s was deleted while in use (cleared temp folder?): made again",
                        parent.as_os_str(),
                    ),
                )?;
            }
            rename.call1((tmp, path))?;
        }
        r => {
            r?;
        }
    }
    Ok(())
}

/// os.replace carries the platform's errno, filename and winerror; warm/log are the server's hooks.
/// Workers may retry a locked file. A synchronous loop caller keeps its original single attempt.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn staging_replace(
    py: Python<'_>,
    tmp: &Bound<'_, PyAny>,
    path: &Bound<'_, PyAny>,
    waits: Vec<f64>,
    cached: bool,
    rename: &Bound<'_, PyAny>,
    warm: Option<&Bound<'_, PyAny>>,
    log: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    for attempt in 0..=waits.len() {
        match rename_once(py, tmp, path, rename, log) {
            Ok(()) => {
                if let Some(f) = warm {
                    f.call1((path,))?;
                }
                if attempt > 0 && !cached {
                    let p: PathBuf = path.extract()?;
                    log.call_method1("info",("%s was held (Windows: the game or a virus scanner): replaced at try %d",
                                             p.file_name().unwrap_or_default(),attempt+1))?;
                }
                return Ok(true);
            }
            Err(e) if e.is_instance_of::<PyPermissionError>(py) => {
                if let Some(&delay) = waits.get(attempt) {
                    py.detach(|| std::thread::sleep(Duration::from_secs_f64(delay)));
                } else if cached && path.extract::<PathBuf>()?.exists() {
                    let _ = fs::remove_file(tmp.extract::<PathBuf>()?);
                    return Ok(false);
                } else {
                    return Err(e);
                }
            }
            Err(e) => return Err(e),
        }
    }
    unreachable!()
}

// Publish through the existing staging policy. In particular, the event loop delegates
// the replace to the I/O worker, and a held game file may need retries on Windows.
fn link_slot(src: &Path, tmp: &Path) -> io::Result<()> {
    match fs::remove_file(tmp) {
        Ok(()) => (),
        Err(e) if e.kind() == io::ErrorKind::NotFound => (),
        Err(e) => return Err(e),
    }
    if fs::hard_link(src, tmp).is_err() {
        fs::copy(src, tmp)?;
    }
    Ok(())
}

fn place(dst: &Bound<'_, PyAny>, source: impl FnOnce() -> PyResult<PathBuf>) -> PyResult<()> {
    let py = dst.py();
    static STAGING: PyOnceLock<Py<PyModule>> = PyOnceLock::new();
    let staging = STAGING
        .get_or_try_init(py, || py.import("staging").map(Bound::unbind))?
        .bind(py);
    let tmp = staging.call_method1(intern!(py, "tmp_for"), (dst,))?;
    // The temporary path must be chosen before a Python source can run __fspath__.
    let source = source()?;
    let temporary = tmp.extract::<PathBuf>()?;
    py.detach(|| link_slot(&source, &temporary))?;
    staging.call_method1(intern!(py, "replace"), (tmp, dst))?;
    Ok(())
}

#[pyfunction]
fn slot_place(src: &Bound<'_, PyAny>, dst: &Bound<'_, PyAny>) -> PyResult<()> {
    place(dst, || {
        crate::rock_inputs::argument(src.py(), "src", src.extract())
    })
}

// Only the destination crosses the Python staging boundary.
pub(super) fn place_shape(py: Python<'_>, src: PathBuf, dst: PathBuf) -> PyResult<()> {
    place(&dst.into_pyobject(py)?, || Ok(src))
}

#[pyfunction]
fn staging_read_held<'py>(
    py: Python<'py>,
    read: &Bound<'py, PyAny>,
    waits: Vec<f64>,
) -> PyResult<Bound<'py, PyAny>> {
    for delay in waits {
        match read.call0() {
            Err(e) if e.is_instance_of::<PyPermissionError>(py) => {
                py.detach(|| std::thread::sleep(Duration::from_secs_f64(delay)))
            }
            r => return r,
        }
    }
    read.call0()
}

/// Publish the buffer used for the digest. Separate writers can race only
/// to install identical bytes. Use the game's normal retry/warm path.
#[pyfunction]
fn skin_blob(py: Python<'_>, out: PathBuf, basename: &str, blob: &[u8], replace: &Bound<'_, PyAny>)
    -> PyResult<(String, String)> {
    let base = Path::new(basename);
    let (stem, ext) = basename.rsplit_once('.').filter(|_| base.components().count() == 1)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "skin file name"))?;
    let digest = py.detach(|| format!("{:x}", Sha256::digest(blob)));
    let name = format!("{stem}_{digest}.{ext}");
    let dest = out.join(&name);
    if !dest.exists() {
        let dir = directory(&dest).unwrap_or(out);
        fs::create_dir_all(&dir)?;
        let temp = loop {
            let serial = SERIAL.fetch_add(1, Ordering::Relaxed);
            let path = dir.join(format!("skin_{}_{serial}.tmp", std::process::id()));
            match fs::File::create_new(&path) {
                Ok(mut file) => {
                    use std::io::Write;
                    let result = py.detach(|| file.write_all(blob));
                    drop(file);
                    if let Err(error) = result {
                        let _ = fs::remove_file(&path);
                        return Err(error.into());
                    }
                    break path;
                }
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e.into()),
            }
        };
        if let Err(error) = replace.call1((&temp, &dest)) {
            let _ = fs::remove_file(temp);
            if !dest.is_file() { return Err(error); }
        }
    }
    Ok((name, digest))
}

/// Only parts referenced by this private manifest exist in this version.
#[pyfunction]
fn publish_skin<'py>(py: Python<'py>, private: PathBuf, out: PathBuf, vfs: &str, data: &Bound<'py, PyDict>,
                     names: BTreeMap<String, String>, replace: &Bound<'py, PyAny>)
    -> PyResult<(String, String, BTreeMap<String, String>)> {
    let mut files = BTreeMap::new();
    for (what, name) in &names {
        let Some(entry) = data.get_item(what)? else { continue };
        let Ok(part) = entry.cast::<PyDict>() else { continue };
        if !part.contains("shape")? { continue; }
        let bytes = py.detach(|| fs::read(private.join(name)))?;
        let (filename, _) = skin_blob(py, out.clone(), name, &bytes, replace)?;
        part.set_item("shape", format!("{vfs}/{filename}"))?;
        files.insert(what.clone(), filename);
    }
    let kwargs = PyDict::new(py);
    kwargs.set_item("separators", (",", ":"))?;
    let json: String = py.import("json")?.call_method("dumps", (data,), Some(&kwargs))?.extract()?;
    let basename = names.get("json").ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "skin manifest name"))?;
    let (name, digest) = skin_blob(py, out, basename, json.as_bytes(), replace)?;
    let path = format!("{vfs}/{name}");
    files.insert("json".into(), name);
    Ok((path, digest, files))
}

// A session handle pins the parent during every operation. A name is exactly one
// normal component on both platforms. Never traverse a producer's link.
struct Session {
    // On Windows this handle denies rename/delete for the operation lifetime.
    #[cfg_attr(windows, allow(dead_code))]
    directory_handle: fs::File,
    #[cfg(windows)]
    path: PathBuf,
}

fn basename(name: &str) -> bool {
    !name.is_empty()
        && !name.ends_with(['.', ' '])
        && !name.contains(['/', '\\', ':', '\0'])
        && Path::new(name).components().count() == 1
}

impl Session {
    fn open(path: &Path) -> io::Result<Self> {
        let mut opts = fs::OpenOptions::new();
        opts.read(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            opts.custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW);
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            use windows_sys::Win32::Storage::FileSystem::*;
            opts.custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
                .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE);
        }
        let dir = opts.open(path)?;
        if !dir.metadata()?.is_dir() || Self::reparse(&dir)? {
            return Err(io::Error::other("invalid road session directory"));
        }
        Ok(Self {
            directory_handle: dir,
            #[cfg(windows)]
            path: fs::canonicalize(path)?,
        })
    }

    fn reparse(_file: &fs::File) -> io::Result<bool> {
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
            return Ok(_file.metadata()?.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0);
        }
        #[cfg(unix)]
        {
            Ok(false)
        }
    }

    fn file(&self, name: &str, create: bool) -> io::Result<fs::File> {
        if !basename(name) {
            return Err(io::Error::other("invalid road session filename"));
        }
        #[cfg(unix)]
        let file = {
            use std::os::fd::{AsRawFd, FromRawFd};
            let name = std::ffi::CString::new(name)?;
            let flags = if create {
                libc::O_CREAT | libc::O_EXCL | libc::O_WRONLY
            } else {
                libc::O_RDONLY
            };
            // No slash, no final link, and a FIFO cannot block the metadata check.
            let fd = unsafe {
                libc::openat(
                    self.directory_handle.as_raw_fd(),
                    name.as_ptr(),
                    flags | libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_NONBLOCK,
                    0o600 as libc::c_uint,
                )
            };
            if fd < 0 {
                return Err(io::Error::last_os_error());
            }
            unsafe { fs::File::from_raw_fd(fd) }
        };
        #[cfg(windows)]
        let file = {
            use std::os::windows::fs::OpenOptionsExt;
            use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_OPEN_REPARSE_POINT;
            // Verbatim absolute paths disable Win32 DOS device-name and dot normalization.
            fs::OpenOptions::new()
                .read(!create)
                .write(create)
                .create_new(create)
                .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
                .open(self.path.join(name))?
        };
        if !file.metadata()?.is_file() || Self::reparse(&file)? {
            return Err(io::Error::other("not a regular road session file"));
        }
        Ok(file)
    }

    fn install(&self, temp: &str, dest: &str) -> io::Result<()> {
        #[cfg(unix)]
        {
            use std::os::fd::AsRawFd;
            let fd = self.directory_handle.as_raw_fd();
            let (src, dst) = (std::ffi::CString::new(temp)?, std::ffi::CString::new(dest)?);
            if unsafe { libc::renameat(fd, src.as_ptr(), fd, dst.as_ptr()) } != 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        }
        #[cfg(windows)]
        {
            fs::rename(self.path.join(temp), self.path.join(dest))
        }
    }

    fn remove_temp(&self, temp: &str) {
        #[cfg(unix)]
        {
            use std::os::fd::AsRawFd;
            if let Ok(name) = std::ffi::CString::new(temp) {
                unsafe {
                    libc::unlinkat(self.directory_handle.as_raw_fd(), name.as_ptr(), 0);
                }
            }
        }
        #[cfg(windows)]
        {
            let _ = fs::remove_file(self.path.join(temp));
        }
    }

    fn publish(&self, mut source: impl io::Read, prefix: &str, ext: &str) -> io::Result<String> {
        use std::io::Write;
        let (temp, mut file) = loop {
            let n = SERIAL.fetch_add(1, Ordering::Relaxed);
            let name = format!("road_{}_{n}.tmp", std::process::id());
            match self.file(&name, true) {
                Ok(f) => break (name, f),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e),
            }
        };
        let result = (|| {
            let mut hash = Sha256::new();
            let mut buf = [0u8; 32768];
            loop {
                let n = source.read(&mut buf)?;
                if n == 0 {
                    break;
                }
                file.write_all(&buf[..n])?;
                hash.update(&buf[..n]);
            }
            file.flush()?;
            drop(file);
            let digest = hash.finalize();
            let name = format!("{prefix}_{digest:x}.{ext}");
            let verify = || -> io::Result<()> {
                let mut existing = self.file(&name, false)?;
                let mut hash = Sha256::new();
                io::copy(&mut existing, &mut hash)?;
                if hash.finalize() != digest {
                    return Err(io::Error::other("incorrect road snapshot digest"));
                }
                Ok(())
            };
            if let Err(e) = verify() {
                if e.kind() != io::ErrorKind::NotFound {
                    return Err(e);
                }
                if let Err(install_error) = self.install(&temp, &name) {
                    // Another writer may already have published the same shared town face.
                    verify().map_err(|_| install_error)?;
                }
            }
            Ok(name)
        })();
        self.remove_temp(&temp);
        result
    }

    fn asset(&self, name: &str, prefix: &str) -> io::Result<String> {
        let mut file = self.file(name, false)?;
        if prefix != "town_face" {
            if let Some(expected) = skin_digest(name) {
                let mut hash = Sha256::new();
                io::copy(&mut file, &mut hash)?;
                if format!("{:x}", hash.finalize()) != expected {
                    return Err(io::Error::other("incorrect immutable skin digest"));
                }
                return Ok(name.to_owned());
            }
        }
        self.publish(file, prefix, name.rsplit_once('.').map_or("bin", |(_, ext)| ext))
    }
}

// publish_skin already gave these files immutable names. Verify and reuse them.
fn skin_digest(name: &str) -> Option<&str> {
    let stem = name.strip_prefix("rs_")?.rsplit_once('.')?.0;
    let digest = stem.rsplit_once('_')?.1;
    (digest.len() == 64 && digest.bytes().all(|b| b.is_ascii_hexdigit())).then_some(digest)
}

const MANIFEST_MAX: usize = 64 << 20;

fn manifest_limit() -> io::Error {
    io::Error::other("road manifest too large")
}

// Bound the parsed tree's fan-out as well as the source and output byte buffers.
// Punctuation inside strings is data. serde_json also enforces its nesting limit.
fn check_structure(bytes: &[u8]) -> io::Result<()> {
    let (mut string, mut escape, mut nodes) = (false, false, 0);
    for &b in bytes {
        if escape {
            escape = false;
        } else if string && b == b'\\' {
            escape = true;
        } else if b == b'"' {
            string = !string;
        } else if !string && matches!(b, b'{' | b'[' | b',' | b':') {
            nodes += 1;
            if nodes > 1_000_000 {
                return Err(manifest_limit());
            }
        }
    }
    Ok(())
}

struct BoundedJson(Vec<u8>);
impl io::Write for BoundedJson {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        if buf.len() > MANIFEST_MAX - self.0.len() {
            return Err(manifest_limit());
        }
        self.0.extend_from_slice(buf);
        Ok(buf.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

struct RoadManifest<'a> {
    session: &'a Session,
    vfs: &'a str,
    prefix: &'a str,
    assets: BTreeMap<(bool, String), String>,
    slots: Option<BTreeSet<String>>,
}

impl RoadManifest<'_> {
    fn capture(&mut self, value: &mut serde_json::Value, part: Option<&str>, shared: bool) -> io::Result<()> {
        match value {
            serde_json::Value::Object(obj) => {
                for (field, v) in obj {
                    if let Some(path) = v.as_str().filter(|_| matches!(field.as_str(), "shape" | "texture")) {
                        let normal = path.replace('\\', "/");
                        if let Some(name) = normal.strip_prefix(self.vfs) {
                            if !basename(name) || path != normal {
                                return Err(io::Error::other("invalid managed road reference"));
                            }
                            let key = (shared, name.to_owned());
                            if !self.assets.contains_key(&key) {
                                let prefix = if shared { "town_face" } else { self.prefix };
                                let safe = self.session.asset(name, prefix)?;
                                self.assets.insert(key.clone(), format!("{}{safe}", self.vfs));
                            }
                            *v = self.assets[&key].clone().into();
                            match (part, field.as_str(), &mut self.slots) {
                                (Some(w), "shape", Some(slots)) => {
                                    slots.insert(w.to_owned());
                                }
                                _ => self.slots = None,
                            }
                        }
                    } else {
                        self.capture(v, None, shared)?;
                    }
                }
            }
            serde_json::Value::Array(items) => {
                for v in items {
                    self.capture(v, None, shared)?;
                }
            }
            _ => (),
        }
        Ok(())
    }
}

// source and rewritten inline text come from the same checked handles as the digest.
// The slot preparer receives only verified immutable copies.
type RoadSnapshot = (
    String,
    Option<BTreeSet<String>>,
    Option<String>,
    Option<String>,
    BTreeMap<String, String>,
);

#[pyfunction]
fn road_swap_snapshot(
    py: Python<'_>,
    out: PathBuf,
    path: &str,
    prefix: &str,
    manifest: bool,
    inline: bool,
    _replace: &Bound<'_, PyAny>,
) -> PyResult<RoadSnapshot> {
    use std::io::Read;
    let (vfs, name) = path
        .rsplit_once('/')
        .filter(|(_, n)| basename(n) && basename(prefix))
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "road session path"))?;
    py.detach(|| -> io::Result<_> {
        let session = Session::open(&out)?;
        if !manifest {
            let safe = session.asset(name, prefix)?;
            return Ok((
                format!("{vfs}/{safe}"),
                None,
                None,
                None,
                BTreeMap::from([(name.into(), safe)]),
            ));
        }
        let mut bytes = Vec::new();
        session
            .file(name, false)?
            .take(MANIFEST_MAX as u64 + 1)
            .read_to_end(&mut bytes)?;
        if bytes.len() > MANIFEST_MAX {
            return Err(manifest_limit());
        }
        let immutable = skin_digest(name);
        if immutable.is_some_and(|expected| format!("{:x}", Sha256::digest(&bytes)) != expected) {
            return Err(io::Error::other("incorrect immutable manifest digest"));
        }
        check_structure(&bytes)?;
        let inline_text = |bytes: &[u8]| -> io::Result<Option<String>> {
            if !inline || bytes.len() > (1 << 20) {
                return Ok(None);
            }
            Ok(Some(
                std::str::from_utf8(bytes).map_err(io::Error::other)?.trim().to_owned(),
            ))
        };
        let original = inline_text(&bytes)?;
        let mut doc: serde_json::Value = serde_json::from_slice(&bytes)?;
        let fields = doc
            .as_object_mut()
            .ok_or_else(|| io::Error::other("expected road manifest"))?;
        let dir = format!("{vfs}/");
        let mut capture = RoadManifest {
            session: &session,
            vfs: &dir,
            prefix,
            assets: BTreeMap::new(),
            slots: Some(BTreeSet::new()),
        };
        for (what, entry) in fields {
            capture.capture(entry, Some(what), what == "townsigns")?;
        }
        if original.is_some() && capture.slots.as_ref().is_some_and(|s| s.is_empty()) {
            return Ok((path.to_owned(), capture.slots, original, None, BTreeMap::new()));
        }
        let rewritten = capture.assets.iter().any(|((_, src), dst)| src != &dst[dir.len()..]);
        if rewritten {
            bytes.clear();
            let mut bounded = BoundedJson(bytes);
            serde_json::to_writer(&mut bounded, &doc)?;
            bytes = bounded.0;
        }
        let safe = if immutable.is_some() && !rewritten {
            name.to_owned()
        } else {
            session.publish(bytes.as_slice(), prefix, "json")?
        };
        let aliases = capture
            .assets
            .into_iter()
            .filter(|((shared, _), _)| !shared)
            .map(|((_, source), dest)| (source, dest[dir.len()..].to_owned()))
            .collect();
        Ok((
            format!("{vfs}/{safe}"),
            capture.slots,
            original,
            inline_text(&bytes)?,
            aliases,
        ))
    })
    .map_err(|e| {
        if e.to_string() == "road manifest too large" {
            pyo3::exceptions::PyOverflowError::new_err(e.to_string())
        } else {
            e.into()
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_SWAP_SNAPSHOT_VERSION", 2)?;
    m.add_function(wrap_pyfunction!(road_swap_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(skin_blob, m)?)?;
    m.add_function(wrap_pyfunction!(publish_skin, m)?)?;
    m.add_function(wrap_pyfunction!(staging_dir, m)?)?;
    m.add_function(wrap_pyfunction!(staging_tmp, m)?)?;
    m.add_function(wrap_pyfunction!(staging_warm, m)?)?;
    m.add_function(wrap_pyfunction!(staging_replace, m)?)?;
    m.add("SLOT_PLACE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(slot_place, m)?)?;
    m.add_function(wrap_pyfunction!(staging_read_held, m)?)
}
