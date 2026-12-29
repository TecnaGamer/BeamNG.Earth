//! Rust owns the eviction policy. Retain the exact arrays held by callers.
//! Neither Python callbacks nor freeing displaced arrays may hold the lock.
mod core;
use core::{Cache, Key};
use pyo3::{
    prelude::*,
    types::{PyDict, PySet},
};
use std::sync::Mutex;

type Handle = Py<PyAny>;

#[pyclass(frozen, module = "earthfast")]
pub struct ChunkCache {
    #[pyo3(get)]
    cap: usize,
    inner: Mutex<Cache<Handle>>,
}

impl ChunkCache {
    pub fn lookup<'py>(
        &self,
        py: Python<'py>,
        k: Key,
        clean: bool,
        coords: bool,
    ) -> Option<(Bound<'py, PyAny>, Option<Bound<'py, PyAny>>)> {
        let mut cache = self.inner.lock().unwrap();
        let u = cache.get(k, clean)?.bind(py).clone();
        let geo = if coords {
            cache.get_geo(k).map(|g| g.bind(py).clone())
        } else {
            None
        };
        Some((u, geo))
    }
    pub fn store(&self, k: Key, u: Handle, geo: Option<Handle>) {
        let old = self.inner.lock().unwrap().put(k, u, geo);
        drop(old);
    }
    pub fn attach(&self, k: Key, geo: Handle) {
        let old = self.inner.lock().unwrap().put_geo(k, geo);
        drop(old);
    }
}

#[pymethods]
impl ChunkCache {
    #[new]
    #[pyo3(signature=(cap=core::HEIGHT_LIMIT))]
    fn new(cap: usize) -> Self {
        Self {
            cap,
            inner: Mutex::new(Cache::new(cap)),
        }
    }
    fn clear(&self) {
        let old = std::mem::replace(&mut *self.inner.lock().unwrap(), Cache::new(self.cap));
        drop(old);
    }
    fn get<'py>(&self, py: Python<'py>, k: Key) -> Option<Bound<'py, PyAny>> {
        self.lookup(py, k, false, false).map(|(u, _)| u)
    }
    #[pyo3(name = "get_geo")]
    fn fetch_coordinates<'py>(&self, py: Python<'py>, k: Key) -> Option<Bound<'py, PyAny>> {
        self.inner
            .lock()
            .unwrap()
            .get_geo(k)
            .map(|v| v.bind(py).clone())
    }
    #[pyo3(signature=(k,u,geo=None))]
    fn put(&self, k: Key, u: Handle, geo: Option<Handle>) {
        self.store(k, u, geo);
    }
    fn put_geo(&self, k: Key, geo: Option<Handle>) {
        if let Some(g) = geo {
            self.attach(k, g);
        }
    }
    fn mark_dirty(&self, ks: &Bound<'_, PyAny>) -> PyResult<()> {
        let keys = ks
            .try_iter()?
            .map(|k| k?.extract::<Key>())
            .collect::<PyResult<Vec<_>>>()?;
        let mut c = self.inner.lock().unwrap();
        for k in keys {
            c.mark(k);
        }
        Ok(())
    }
    fn any_dirty(&self, ks: &Bound<'_, PyAny>) -> PyResult<bool> {
        let keys = ks
            .try_iter()?
            .map(|k| k?.extract::<Key>())
            .collect::<PyResult<Vec<_>>>()?;
        let cache = self.inner.lock().unwrap();
        Ok(keys.into_iter().any(|key| cache.dirty(key)))
    }

    // Diagnostic snapshots, in eviction order. The grid never builds these.
    #[getter]
    fn chunks<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let values: Vec<_> = self
            .inner
            .lock()
            .unwrap()
            .chunks
            .entries()
            .map(|(k, (v, _))| (k, v.bind(py).clone()))
            .collect();
        let out = PyDict::new(py);
        for (k, v) in values {
            out.set_item(k, v)?;
        }
        Ok(out)
    }
    #[pyo3(name = "drop")]
    fn invalidate(&self, ks: &Bound<'_, PyAny>) -> PyResult<()> {
        let keys = ks
            .try_iter()?
            .map(|k| k?.extract::<Key>())
            .collect::<PyResult<Vec<_>>>()?;
        let mut c = self.inner.lock().unwrap();
        let displaced: Vec<_> = keys.into_iter().map(|k| c.invalidate(k)).collect();
        drop(c);
        drop(displaced);
        Ok(())
    }

    fn wet_lookup<'py>(&self, py: Python<'py>, keys: Vec<Key>) -> PyResult<Bound<'py, PyDict>> {
        let c = self.inner.lock().unwrap();
        let rows: Vec<_> = keys
            .into_iter()
            .filter_map(|k| c.wet_at(k).map(|v| (k, v.bind(py).clone())))
            .collect();
        drop(c);
        let out = PyDict::new(py);
        for (k, v) in rows {
            out.set_item(k, v)?;
        }
        Ok(out)
    }

    fn wet_commit(&self, keys: Vec<Key>, fresh: Vec<(Key, Handle)>) {
        let old = self.inner.lock().unwrap().wet_commit(&keys, fresh);
        drop(old);
    }

    #[getter(wet)]
    fn masks<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let values: Vec<_> = self
            .inner
            .lock()
            .unwrap()
            .wet
            .entries()
            .map(|(k, v)| (k, v.bind(py).clone()))
            .collect();
        let out = PyDict::new(py);
        for (k, v) in values {
            out.set_item(k, v)?;
        }
        Ok(out)
    }
    #[getter(geo)]
    fn coordinates<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let values: Vec<_> = self
            .inner
            .lock()
            .unwrap()
            .geo
            .entries()
            .map(|(k, v)| (k, v.bind(py).clone()))
            .collect();
        let out = PyDict::new(py);
        for (k, v) in values {
            out.set_item(k, v)?;
        }
        Ok(out)
    }
    #[getter]
    fn dirty<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
        let keys: Vec<_> = self
            .inner
            .lock()
            .unwrap()
            .chunks
            .entries()
            .filter_map(|(k, (_, d))| d.then_some(k))
            .collect();
        PySet::new(py, keys)
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CHUNK_CACHE_ABI", 2)?;
    m.add("CHUNK_CACHE", core::HEIGHT_LIMIT)?;
    m.add("CHUNK_GEO_CACHE", core::GEO_LIMIT)?;
    m.add_class::<ChunkCache>()?;
    Ok(())
}
