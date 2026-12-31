use numpy::{ndarray::Zip, PyReadonlyArrayDyn, PyReadwriteArrayDyn, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyValueError, PyZeroDivisionError},
    prelude::*,
};

pub mod core;
use self::core::Footprint;

#[pyfunction]
fn texture_gutter(px: i64) -> i64 {
    core::border(px)
}

#[pyfunction]
fn gutter_square(x0: f64, y0: f64, size: f64, px: i64) -> PyResult<(f64, f64, f64)> {
    Footprint::new(px)
        .square(x0, y0, size)
        .ok_or_else(|| PyZeroDivisionError::new_err("float division by zero"))
}

/// Fill the caller's private output in one pass. A zero width leaves the last
/// division to NumPy so that its error mode and warnings are honoured.
#[pyfunction]
fn gutter_uv(
    planar: PyReadonlyArrayDyn<'_, f64>,
    px: i64,
    mut out: PyReadwriteArrayDyn<'_, f64>,
) -> PyResult<()> {
    if planar.shape() != out.shape() {
        return Err(PyValueError::new_err("gutter UV shape mismatch"));
    }
    let footprint = Footprint::new(px);
    if px != 0 && planar.is_c_contiguous() && out.is_c_contiguous() {
        for (v, u) in out.as_slice_mut()?.iter_mut().zip(planar.as_slice()?) {
            *v = footprint.uv(*u);
        }
    } else {
        Zip::from(out.as_array_mut())
            .and(planar.as_array())
            .for_each(|v, &u| {
                *v = if px == 0 {
                    footprint.texel(u)
                } else {
                    footprint.uv(u)
                };
            });
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TEXTURE_GUTTER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(texture_gutter, m)?)?;
    m.add_function(wrap_pyfunction!(gutter_square, m)?)?;
    m.add_function(wrap_pyfunction!(gutter_uv, m)?)?;
    Ok(())
}
