//! Array adapters for the terrain material transforms. Pillow still owns
//! decoding and resizing, including the float32 bilinear detail resize.
mod core;

use numpy::{IntoPyArray, PyArray2, PyArray3, PyReadonlyArray2, PyReadonlyArray3};
use pyo3::prelude::*;

fn pixels(rgb: PyReadonlyArray3<'_, u8>) -> PyResult<(usize, usize, Vec<u8>)> {
    let a = rgb.as_array();
    let (h, w, channels) = a.dim();
    if channels != 3 || h == 0 || w == 0 {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "expected a nonempty RGB texture",
        ));
    }
    let data = match a.as_slice() {
        Some(bytes) => bytes.to_vec(),
        None => a.iter().copied().collect(),
    };
    Ok((h, w, data))
}

#[pyfunction]
fn terrain_rgb<'py>(
    py: Python<'py>,
    rgb: PyReadonlyArray3<'py, u8>,
    kind: &str,
) -> PyResult<Bound<'py, PyArray3<u8>>> {
    let (h, w, mut data) = pixels(rgb)?;
    let transform = match kind {
        "normal" => core::normal,
        "recentre" => core::recentre,
        _ => {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "unknown terrain colour transform",
            ))
        }
    };
    py.detach(|| transform(&mut data));
    Ok(numpy::ndarray::Array3::from_shape_vec((h, w, 3), data)
        .unwrap()
        .into_pyarray(py))
}

#[pyfunction]
fn terrain_detail<'py>(
    py: Python<'py>,
    rgb: PyReadonlyArray3<'py, u8>,
    kind: &str,
) -> PyResult<Bound<'py, PyArray2<f32>>> {
    let (h, w, data) = pixels(rgb)?;
    let layer = py.detach(|| core::detail(&data, kind));
    Ok(numpy::ndarray::Array2::from_shape_vec((h, w), layer)
        .unwrap()
        .into_pyarray(py))
}

#[pyfunction]
fn terrain_detail_bytes<'py>(
    py: Python<'py>,
    values: PyReadonlyArray2<'py, f32>,
) -> Bound<'py, PyArray2<u8>> {
    let a = values.as_array();
    let data = core::quantize(a.as_standard_layout().as_slice().unwrap());
    numpy::ndarray::Array2::from_shape_vec(a.dim(), data)
        .unwrap()
        .into_pyarray(py)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_TEX_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_rgb, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_detail, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_detail_bytes, m)?)?;
    Ok(())
}
