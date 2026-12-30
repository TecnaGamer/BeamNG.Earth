//! Mod and companion release checks. The host owns the network session,
//! file context managers and user callbacks. Reopen the destination for
//! verification so changes on disk cannot be hidden by an in-flight hash.
mod core;

use pyo3::{
    exceptions::PyOSError,
    prelude::*,
    types::{PyBytes, PyString},
};
use sha2::{Digest, Sha256};

fn failure(kind: &Bound<'_, PyAny>, message: &str) -> PyErr {
    match kind.call1((message,)) {
        Ok(value) => PyErr::from_value(value),
        Err(e) => e,
    }
}

fn caused(kind: &Bound<'_, PyAny>, prefix: &str, err: PyErr) -> PyResult<()> {
    let py = kind.py();
    let wrapped = failure(kind, &format!("{prefix} ({})", err.value(py).str()?));
    wrapped.set_cause(py, Some(err));
    Err(wrapped)
}

#[pyfunction]
fn addon_approved(
    best: &Bound<'_, PyAny>,
    offer: &Bound<'_, PyAny>,
    changed: &Bound<'_, PyAny>,
) -> PyResult<()> {
    if !offer.is_none() && offer.ne(best.get_item("asset")?.get_item("sha256")?)? {
        return Err(PyErr::from_value(changed.call0()?));
    }
    Ok(())
}

#[pyfunction]
fn addon_sha256(file: &Bound<'_, PyAny>) -> PyResult<String> {
    let mut hash = Sha256::new();
    loop {
        let chunk = file
            .call_method1("read", (1 << 20,))?
            .cast_into::<PyBytes>()?;
        let bytes = chunk.as_bytes();
        if bytes.is_empty() {
            break;
        }
        file.py().detach(|| hash.update(bytes));
    }
    Ok(format!("{:x}", hash.finalize()))
}

#[pyfunction]
fn addon_fetch(
    asset: &Bound<'_, PyAny>,
    dest: &Bound<'_, PyAny>,
    progress: &Bound<'_, PyAny>,
    download: &Bound<'_, PyAny>,
    copy: &Bound<'_, PyAny>,
    host: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = asset.py();
    if asset.call_method1("get", ("path",))?.is_truthy()? {
        if let Err(e) = copy.call1((asset.get_item("path")?, dest)) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
            host.call_method1("_remove", (dest,))?;
            return caused(
                &host.getattr("AddonError")?,
                "could not copy the local file",
                e,
            );
        }
    } else {
        download.call1((
            asset.get_item("url")?,
            dest,
            asset.get_item("size")?,
            progress,
        ))?;
    }
    let size = asset.get_item("size")?;
    if (size.is_truthy()?
        && host
            .getattr("os")?
            .getattr("path")?
            .call_method1("getsize", (dest,))?
            .ne(&size)?)
        || host
            .call_method1("sha256_file", (dest,))?
            .ne(asset.get_item("sha256")?)?
    {
        host.call_method1("_remove", (dest,))?;
        return Err(failure(&host.getattr("AddonError")?, core::MISMATCH));
    }
    Ok(())
}

#[pyfunction]
fn addon_download(
    receive: &Bound<'_, PyAny>,
    url: &Bound<'_, PyAny>,
    dest: &Bound<'_, PyAny>,
    size: &Bound<'_, PyAny>,
    progress: &Bound<'_, PyAny>,
    error: &Bound<'_, PyAny>,
    remove: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = receive.py();
    match receive.call1((url, dest, size, progress)) {
        // netfetch.FetchError is also an OSError.
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            remove.call1((dest,))?;
            caused(error, "the download failed", e)
        }
        Err(e) if e.is_instance(py, error) => {
            remove.call1((dest,))?;
            Err(e)
        }
        result => result.map(|_| ()),
    }
}

#[pyfunction]
fn addon_accept(
    resp: &Bound<'_, PyAny>,
    session: &Bound<'_, PyAny>,
    error: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let url = resp.call_method0("geturl")?.cast_into::<PyString>()?;
    core::check_redirect(url.to_str()?).map_err(|why| failure(error, why))?;
    session.setattr("status", resp.getattr("status")?)
}

struct Chunk<'py>(Bound<'py, PyBytes>);
impl AsRef<[u8]> for Chunk<'_> {
    fn as_ref(&self) -> &[u8] {
        self.0.as_bytes()
    }
}

#[pyfunction]
fn addon_transfer(
    resp: &Bound<'_, PyAny>,
    session: &Bound<'_, PyAny>,
    file: &Bound<'_, PyAny>,
    size: &Bound<'_, PyAny>,
    progress: &Bound<'_, PyAny>,
    host: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let chunk = host.getattr("CHUNK")?;
    let error = host.getattr("AddonError")?;
    core::transfer(
        host.getattr("DL_MAX")?.extract()?,
        || {
            Ok(Chunk(
                resp.call_method1("read", (&chunk,))?
                    .cast_into::<PyBytes>()?,
            ))
        },
        |data, done| {
            file.call_method1("write", (data.0,))?;
            session.setattr("nbytes", done)?;
            if progress.is_truthy()? {
                progress.call1((done, size))?;
            }
            Ok(())
        },
        || failure(&error, core::TOO_LARGE),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ADDON_INSTALL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(addon_approved, m)?)?;
    m.add_function(wrap_pyfunction!(addon_sha256, m)?)?;
    m.add_function(wrap_pyfunction!(addon_fetch, m)?)?;
    m.add_function(wrap_pyfunction!(addon_download, m)?)?;
    m.add_function(wrap_pyfunction!(addon_accept, m)?)?;
    m.add_function(wrap_pyfunction!(addon_transfer, m)?)
}
