//! Source validation and cache selection. URL policy, bounded request I/O,
//! JSON decoding, atomic publication and Pillow stay with the host adapters.
mod core;
use pyo3::{
    exceptions::{PyException, PyValueError},
    prelude::*,
    types::{PyBytes, PyDict, PyInt, PyList},
};
use std::path::PathBuf;

struct Pack<'a, 'py> {
    cache: &'a Bound<'py, PyAny>,
    allowed: &'a Bound<'py, PyDict>,
    fetch: &'a Bound<'py, PyAny>,
    publish: &'a Bound<'py, PyAny>,
}

impl<'py> Pack<'_, 'py> {
    fn manifest(
        &self,
        url: &str,
        limits: (u64, u64, u64),
        cached: &Bound<'py, PyAny>,
        loads: &Bound<'py, PyAny>,
    ) -> PyResult<core::Manifest> {
        let (max_manifest, max_source, max_pack) = limits;
        let name = format!("{}.json", core::digest(url.as_bytes()));
        let path = self.cache.call_method1("joinpath", (name,))?;
        let raw = match self.fetch.call1((None::<String>, max_manifest)) {
            Ok(body) => body,
            Err(e) if e.is_instance_of::<PyException>(self.cache.py()) => {
                cached.call1((&path, max_manifest))?
            }
            Err(e) => return Err(e),
        };
        if raw.len()? as u64 > max_manifest {
            return Err(PyValueError::new_err("manifest exceeds size limit"));
        }
        let manifest = loads.call1((&raw,))?;
        if !manifest.call_method1("get", ("format",))?.eq(1)? {
            return Err(PyValueError::new_err("unsupported texture manifest"));
        }
        let files = manifest.call_method1("get", ("files",))?;
        let Ok(files) = files.cast::<PyList>() else {
            return Err(PyValueError::new_err("unsupported texture manifest"));
        };
        let mut out = core::Manifest::new(max_source, max_pack);
        for item in files.iter() {
            let name = item.get_item("path")?;
            let size = item.get_item("size")?;
            let digest = item.get_item("sha256")?;
            let name = if self.allowed.contains(&name)? {
                Some(name.extract()?)
            } else {
                None
            };
            let size = if size.is_exact_instance_of::<PyInt>() {
                size.extract().unwrap_or(0)
            } else {
                0
            };
            out.add(name, size, digest.extract().unwrap_or(""))
                .map_err(PyValueError::new_err)?;
        }
        self.publish.call1((path, raw))?;
        Ok(out)
    }

    fn source(
        &self,
        file: &core::Source,
        buffer: &mut [u8],
        decode: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = self.cache.py();
        let path = self
            .cache
            .call_method1("joinpath", ("sources", file.basename()))?;
        let local: PathBuf = path.extract()?;
        if !py.detach(|| file.cached(&local, buffer)) {
            let body = self.fetch.call1((&file.name, file.size))?;
            let bytes = body.cast::<PyBytes>()?.as_bytes();
            if !py.detach(|| file.matches(bytes)) {
                return Err(PyValueError::new_err("texture verification failed"));
            }
            self.publish.call1((&path, body))?;
        }
        decode.call1((&path,))?;
        Ok(path.str()?.into_any())
    }
}

#[pyfunction]
fn cliff_resolve<'py>(
    url: &str,
    cache: &Bound<'py, PyAny>,
    allowed: &Bound<'py, PyDict>,
    limits: (u64, u64, u64),
    fetch: &Bound<'py, PyAny>,
    cached: &Bound<'py, PyAny>,
    loads: &Bound<'py, PyAny>,
    publish: &Bound<'py, PyAny>,
    decode: &Bound<'py, PyAny>,
    diagnostic: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = cache.py();
    let result = PyDict::new(py);
    let pack = Pack {
        cache,
        allowed,
        fetch,
        publish,
    };
    let manifest = match pack.manifest(url, limits, cached, loads) {
        Ok(m) => m,
        Err(e) if e.is_instance_of::<PyException>(py) => {
            let reason = e.value(py).str()?;
            diagnostic.call1((format!(
                "Cliffs: optional texture pack unavailable ({reason}); using bundled textures."
            ),))?;
            return Ok(result);
        }
        Err(e) => return Err(e),
    };
    let mut buffer = vec![0; core::BUFFER];
    for file in manifest.files {
        match pack.source(&file, &mut buffer, decode) {
            Ok(path) => result.set_item(allowed.as_any().get_item(&file.name)?, path)?,
            Err(e) if e.is_instance_of::<PyException>(py) => {
                let reason = e.value(py).str()?;
                diagnostic.call1((format!("Cliffs: using bundled {} ({reason}).", file.name),))?;
            }
            Err(e) => return Err(e),
        }
    }
    Ok(result)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CLIFF_PACK_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cliff_resolve, m)?)?;
    Ok(())
}
