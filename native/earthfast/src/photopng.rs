mod core;
use numpy::PyReadonlyArray3;
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

#[pyfunction]
fn terrain_png<'py>(
    py: Python<'py>,
    rgb: PyReadonlyArray3<'py, u8>,
    compress: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let (height, width, channels) = rgb.as_array().dim();
    if channels != 3
        || width == 0
        || height == 0
        || width > i32::MAX as usize
        || height > i32::MAX as usize
    {
        return Err(PyValueError::new_err("expected non-empty RGB image"));
    }
    let pixels = rgb.as_slice()?;
    let size = pixels
        .len()
        .checked_add(height)
        .filter(|&s| s <= isize::MAX as usize)
        .ok_or_else(|| PyValueError::new_err("image too large"))?;
    let raw = PyBytes::new_with(py, size, |raw| {
        py.detach(|| core::rows(pixels, width * 3, raw));
        Ok(())
    })?;
    // Keep the exact block boundaries chosen by the platform zlib.
    let compressed = compress.call1((raw, 0))?.cast_into::<PyBytes>()?;
    let stream = compressed.as_bytes();
    if stream.len() > i32::MAX as usize {
        return Err(PyValueError::new_err("IDAT too large"));
    }
    PyBytes::new_with(py, stream.len() + core::OVERHEAD, |dst| {
        py.detach(|| core::assemble(width as u32, height as u32, stream, dst));
        Ok(())
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PHOTO_PNG_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_png, m)?)
}
