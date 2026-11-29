//! Temporary files stay on the game's filesystem, outside its watched user directory.
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, SystemTime};

use pyo3::exceptions::{PyFileNotFoundError, PyPermissionError};
use pyo3::prelude::*;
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

#[pyfunction]
fn staging_link(py: Python<'_>, src: PathBuf, tmp: PathBuf) -> PyResult<()> {
    py.detach(|| -> io::Result<()> {
        match fs::remove_file(&tmp) {
            Ok(()) => (),
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e),
        }
        if fs::hard_link(&src, &tmp).is_err() {
            fs::copy(src, tmp)?;
        }
        Ok(())
    })?;
    Ok(())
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

/// Assets referenced without a usable slot must survive later writes to the same session name.
/// Hash and copy from one open file: the regular publisher replaces files atomically.
fn snapshot_asset(out: &Path, source: &str, prefix: &str) -> io::Result<String> {
    use std::io::{Seek, Write};
    let mut file = fs::File::open(out.join(source))?;
    let mut hash = Sha256::new();
    io::copy(&mut file, &mut hash)?;
    let ext = Path::new(source).extension().and_then(|s| s.to_str()).unwrap_or("bin");
    let name = format!("{prefix}_{:x}.{ext}", hash.finalize());
    let dest = out.join(&name);
    if dest.is_file() {
        return Ok(name);
    }
    file.rewind()?;
    let dir = directory(&dest).unwrap_or_else(|| out.to_owned());
    fs::create_dir_all(&dir)?;
    let (temp, mut copy) = loop {
        let n = SERIAL.fetch_add(1, Ordering::Relaxed);
        let temp = dir.join(format!("road_{}_{n}.tmp", std::process::id()));
        match fs::File::create_new(&temp) {
            Ok(f) => break (temp, f),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        }
    };
    let result = io::copy(&mut file, &mut copy).and_then(|_| copy.flush());
    drop(copy);
    let result = result.and_then(|_| fs::rename(&temp, &dest));
    if let Err(e) = result {
        let _ = fs::remove_file(temp);
        if !dest.is_file() {
            return Err(e);
        }
    }
    Ok(name)
}

fn basename(name: &str) -> bool {
    !name.is_empty() && name != "." && name != ".." && !name.contains(['/', '\\', ':', '\0'])
}

struct RoadManifest<'a> {
    out: &'a Path,
    vfs: &'a str,
    prefix: &'a str,
    assets: BTreeMap<String, String>,
    // The original inline bytes remain usable if every mutable reference has a slot at send.
    slots: Option<BTreeSet<String>>,
}

impl RoadManifest<'_> {
    fn capture(&mut self, value: &mut serde_json::Value, part: Option<&str>) -> io::Result<()> {
        match value {
            serde_json::Value::Object(obj) => {
                for (field, v) in obj {
                    if let Some(name) = v.as_str().and_then(|p| p.strip_prefix(self.vfs))
                        .filter(|n| basename(n) && matches!(field.as_str(), "shape" | "texture"))
                    {
                        if !self.assets.contains_key(name) {
                            let safe = snapshot_asset(self.out, name, self.prefix)?;
                            self.assets.insert(name.to_owned(), format!("{}{safe}", self.vfs));
                        }
                        *v = self.assets[name].clone().into();
                        match (part, field.as_str(), &mut self.slots) {
                            (Some(w), "shape", Some(slots)) => { slots.insert(w.to_owned()); }
                            _ => self.slots = None,
                        }
                    } else {
                        self.capture(v, None)?;
                    }
                }
            }
            serde_json::Value::Array(items) => {
                for v in items { self.capture(v, None)?; }
            }
            _ => (),
        }
        Ok(())
    }
}

/// A managed road manifest (or exact shape) and its immutable fallback. Runs under the tile
/// publication lock, before the future can hand its files to a tracker. Slot claims stay on the loop.
#[pyfunction]
fn road_swap_snapshot(py: Python<'_>, out: PathBuf, path: &str, prefix: &str, manifest: bool, inline: bool,
                      replace: &Bound<'_, PyAny>) -> PyResult<(String, Option<BTreeSet<String>>)> {
    use std::io::Read;
    let (vfs, name) = path.rsplit_once('/').filter(|(_, n)| basename(n) && basename(prefix))
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "road session path"))?;
    if !manifest {
        let safe = py.detach(|| snapshot_asset(&out, name, prefix))?;
        return Ok((format!("{vfs}/{safe}"), None));
    }
    let (bytes, slots) = py.detach(|| -> io::Result<_> {
        // These are server-generated documents. Bound allocations even on a damaged session file.
        const MAX: u64 = 64 << 20;
        let mut bytes = Vec::new();
        fs::File::open(out.join(name))?.take(MAX + 1).read_to_end(&mut bytes)?;
        if bytes.len() as u64 > MAX { return Err(io::Error::other("road manifest too large")); }
        let mut doc: serde_json::Value = serde_json::from_slice(&bytes)?;
        let fields = doc.as_object_mut().ok_or_else(|| io::Error::other("expected road manifest"))?;
        let dir = format!("{vfs}/");
        let mut capture = RoadManifest {
            out: &out, vfs: &dir, prefix, assets: BTreeMap::new(), slots: Some(BTreeSet::new()),
        };
        for (what, entry) in fields {
            capture.capture(entry, Some(what))?;
        }
        if !capture.assets.is_empty() {
            bytes = serde_json::to_vec(&doc)?;
        }
        Ok((bytes, capture.slots))
    })?;
    if inline && slots.as_ref().is_some_and(|s| s.is_empty()) {
        return Ok((path.to_owned(), slots));
    }
    let (safe, _) = skin_blob(py, out, name, &bytes, replace)?;
    Ok((format!("{vfs}/{safe}"), slots))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(road_swap_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(skin_blob, m)?)?;
    m.add_function(wrap_pyfunction!(publish_skin, m)?)?;
    m.add_function(wrap_pyfunction!(staging_dir, m)?)?;
    m.add_function(wrap_pyfunction!(staging_tmp, m)?)?;
    m.add_function(wrap_pyfunction!(staging_warm, m)?)?;
    m.add_function(wrap_pyfunction!(staging_replace, m)?)?;
    m.add_function(wrap_pyfunction!(staging_link, m)?)?;
    m.add_function(wrap_pyfunction!(staging_read_held, m)?)
}
