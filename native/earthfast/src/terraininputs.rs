//! Fill the final RGBA buffer while each decoded image is live, then
//! release the image before reading the next source. A missing channel
//! still runs all remaining reader and pacing callbacks in caller order.
mod core;
use numpy::{IntoPyArray, PyArray3, PyReadonlyArray3};
use pyo3::{
    exceptions::{PyMemoryError, PyValueError},
    prelude::*,
};

#[pyfunction]
fn terrain_collect<'py>(
    py: Python<'py>,
    color: bool,
    paths: [String; 4],
    ordered: Vec<String>,
    px: usize,
    read: &Bound<'py, PyAny>,
    decode: &Bound<'py, PyAny>,
    pace: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyArray3<u8>>>> {
    let mut pixels = Vec::new();
    let mut complete = true;
    let mut written = 0;
    for path in ordered {
        let mask = core::mask(color, &paths, &path);
        let red_only = if color { mask & 7 == 0 } else { mask & 8 == 0 };
        let image = decode.call1((read.call1((path.as_str(),))?, px, true, red_only))?;
        if image.is_none() {
            complete = false;
        }
        if complete {
            let source = image.extract::<PyReadonlyArray3<'_, u8>>()?;
            let view = source.as_array();
            let (height, width, channels) = view.dim();
            if (height, width) != (px, px) || !matches!(channels, 1 | 3) {
                return Err(PyValueError::new_err(
                    "expected square RGB or monochrome source",
                ));
            }
            let standard = view.as_standard_layout();
            let bytes = standard.as_slice().unwrap();
            py.detach(|| -> PyResult<()> {
                if pixels.is_empty() {
                    pixels = core::initial(color, channels, bytes)
                        .map_err(|_| PyMemoryError::new_err("terrain pack"))?;
                } else {
                    core::copy(color, mask, channels, &mut pixels, bytes);
                }
                Ok(())
            })?;
            written |= mask;
        }
        drop(image);
        pace.call0()?;
    }
    if !complete || written != 15 {
        return Ok(None);
    }
    let array = numpy::ndarray::Array3::from_shape_vec((px, px, 4), pixels)
        .map_err(|_| PyValueError::new_err("invalid terrain pack shape"))?;
    Ok(Some(array.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_INPUT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_collect, m)?)?;
    Ok(())
}
