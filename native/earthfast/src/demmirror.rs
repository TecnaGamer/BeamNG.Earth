//! DEM mirror I/O. Keep the existing F32Z codec, NumPy's read-only mmap
//! and the server's staging.replace_cached publication and retry policy.
mod core;
use crate::f32z;
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyEOFError, PyOSError, PyValueError},
    prelude::*,
};
use std::{fs, path::PathBuf};

#[pyfunction]
fn dem_mirror_read<'py>(
    py: Python<'py>,
    path: &Bound<'py, PyAny>,
    tile: usize,
    packed: bool,
    now: f64,
    age: f64,
    load_npy: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyArray2<f32>>>> {
    let file = path.extract::<PathBuf>()?;
    if packed {
        // Check the count before passing an on-disk size to the decoder.
        // A damaged cache must not trigger a giant allocation.
        let decoded = py.detach(|| {
            if !core::fresh(&file, now, age) {
                return None;
            }
            let bytes = fs::read(file).ok()?;
            let count = tile.checked_mul(tile)?;
            count.checked_mul(4)?;
            if bytes.get(4..12)? != (count as u64).to_le_bytes() {
                return None;
            }
            f32z::unpack(&bytes).ok()
        });
        return decoded
            .map(|v| PyArray1::from_vec(py, v).reshape([tile, tile]))
            .transpose();
    }
    if !py.detach(|| core::fresh(&file, now, age)) {
        return Ok(None);
    }
    match load_npy.call1((path,)) {
        Ok(a) => Ok(a
            .cast_into::<PyArray2<f32>>()
            .ok()
            .filter(|a| a.shape() == [tile, tile])),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyEOFError>(py) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn dem_mirror_write<'py>(
    py: Python<'py>,
    path: &Bound<'py, PyAny>,
    tmp: &Bound<'py, PyAny>,
    data: &Bound<'py, PyAny>,
    packed: bool,
    save_npy: &Bound<'py, PyAny>,
    replace: &Bound<'py, PyAny>,
) -> PyResult<()> {
    let temporary = tmp.extract::<PathBuf>()?;
    let write = || -> PyResult<()> {
        if let Some(parent) = temporary.parent() {
            py.detach(|| fs::create_dir_all(parent))?;
        }
        if packed {
            let flat = data.call_method0("ravel")?;
            let pixels = flat
                .extract::<PyReadonlyArray1<f32>>()?
                .as_slice()?
                .to_vec();
            py.detach(|| -> PyResult<()> {
                let bytes = f32z::pack(&pixels, 1).map_err(PyValueError::new_err)?;
                Ok(fs::write(&temporary, bytes)?)
            })?;
        } else {
            save_npy.call1((tmp, data))?;
        }
        replace.call1((tmp, path))?;
        Ok(())
    };
    let result = write();
    if result.is_err() {
        let _ = py.detach(|| fs::remove_file(temporary));
    }
    result
}

/// Called under Dem._mirror_lock, shared by readers in this process.
#[pyfunction]
fn dem_mirror_charge(
    owner: &Bound<'_, PyAny>,
    tile: usize,
    mb: f64,
    now: f64,
    interval: f64,
) -> PyResult<bool> {
    let bytes = tile
        .checked_mul(tile)
        .and_then(|n| n.checked_mul(4))
        .ok_or_else(|| PyValueError::new_err("invalid DEM mirror dimensions"))?;
    let written = owner.getattr("_mirror_written")?.add(bytes)?;
    let last = owner.getattr("_mirror_pruned")?.extract()?;
    let due = core::due(written.extract()?, last, now, mb, interval);
    if due {
        owner.setattr("_mirror_written", 0)?;
        owner.setattr("_mirror_pruned", now)?;
    } else {
        owner.setattr("_mirror_written", written)?;
    }
    Ok(due)
}

#[pyfunction]
fn dem_mirror_prune(py: Python<'_>, cache: PathBuf, mb: f64) {
    py.detach(|| core::prune(&cache, mb));
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DEM_MIRROR_ABI", 1)?;
    m.add_function(wrap_pyfunction!(dem_mirror_read, m)?)?;
    m.add_function(wrap_pyfunction!(dem_mirror_write, m)?)?;
    m.add_function(wrap_pyfunction!(dem_mirror_charge, m)?)?;
    m.add_function(wrap_pyfunction!(dem_mirror_prune, m)?)?;
    Ok(())
}
