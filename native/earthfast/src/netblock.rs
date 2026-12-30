//! Temporary buffer adapter for netstate and budget. Leave slot encoding to
//! the caller. No borrowed view of shared, concurrently written memory
//! enters Rust.
mod region;

use pyo3::prelude::*;
use region::{Layout, Region, DOWNLOADS, MEMORY};
use std::io;

#[pyclass]
struct WorkerBlock {
    #[pyo3(get)]
    name: String,
    #[pyo3(get)]
    buf: Py<PyAny>,
    region: Option<Region>,
}

#[pymethods]
impl WorkerBlock {
    fn close(&mut self, py: Python<'_>) -> PyResult<()> {
        if let Some(region) = self.region.take() {
            let result = self.buf.call_method0(py, "close");
            #[cfg(unix)]
            if let Some((pid, ref name)) = region.object.owner {
                if pid == std::process::id() {
                    // Only the owner registered for cleanup after a crash.
                    py.import("multiprocessing.resource_tracker")?
                        .call_method1("unregister", (name.to_str().unwrap(), "shared_memory"))?;
                }
            }
            drop(region);
            result?;
        }
        Ok(())
    }
}

fn create(py: Python<'_>, layout: Layout) -> PyResult<Region> {
    let bits = py.import("secrets")?.getattr("randbits")?;
    loop {
        let key = bits.call1((32,))?.extract()?;
        match Region::create(key, layout) {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            other => return Ok(other?),
        }
    }
}

#[pyfunction]
#[pyo3(signature=(name=None))]
fn net_block(py: Python<'_>, name: Option<&str>) -> PyResult<WorkerBlock> {
    block(py, name, DOWNLOADS)
}

#[pyfunction]
#[pyo3(signature=(name=None))]
fn memory_block(py: Python<'_>, name: Option<&str>) -> PyResult<WorkerBlock> {
    block(py, name, MEMORY)
}

fn block(py: Python<'_>, name: Option<&str>, layout: Layout) -> PyResult<WorkerBlock> {
    let region = match name {
        Some(n) => Region::attach(n, layout)?,
        None => create(py, layout)?,
    };
    let map = py.import("mmap")?.getattr("mmap")?;
    #[cfg(unix)]
    let buf = {
        use std::os::fd::AsRawFd;
        let buf = map.call1((region.object.file.as_raw_fd(), layout.0))?;
        if let Some((_, ref key)) = region.object.owner {
            // Keep the packaged server's crash backstop. Attaching workers
            // never start a resource tracker or modify the owner's entry.
            py.import("multiprocessing.resource_tracker")?
                .call_method1("register", (key.to_str().unwrap(), "shared_memory"))?;
        }
        buf
    };
    // The pinned handle prevents mmap from creating an absent section or
    // attaching to a different one between lookup and mapping.
    #[cfg(windows)]
    let buf = map.call1((-1, layout.0, &region.name))?;
    Ok(WorkerBlock {
        name: region.name.clone(),
        buf: buf.unbind(),
        region: Some(region),
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("NET_BLOCK_ABI", 1)?;
    m.add("NET_BLOCK_BYTES", DOWNLOADS.0)?;
    m.add("MEM_BLOCK_ABI", 1)?;
    m.add("MEM_BLOCK_BYTES", MEMORY.0)?;
    m.add_function(wrap_pyfunction!(memory_block, m)?)?;
    m.add_function(wrap_pyfunction!(net_block, m)?)?;
    Ok(())
}
