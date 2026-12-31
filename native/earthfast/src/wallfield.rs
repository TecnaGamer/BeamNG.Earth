//! Transitional NumPy boundary. The same kernels build in world-server.
pub mod core;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

fn invalid() -> PyErr {
    PyValueError::new_err("inconsistent wall field dimensions or halo")
}

fn square<T: numpy::Element>(
    py: Python<'_>,
    field: Option<(usize, Vec<T>)>,
) -> PyResult<Bound<'_, PyArray2<T>>> {
    let (n, data) = field.ok_or_else(invalid)?;
    Ok(Array2::from_shape_vec((n, n), data)
        .map_err(|_| invalid())?
        .into_pyarray(py))
}

#[pyfunction]
fn wall_edge<'py>(
    py: Python<'py>,
    mask: PyReadonlyArray2<'py, bool>,
    feather: usize,
) -> PyResult<Bound<'py, PyArray2<u8>>> {
    let n = mask.shape()[0];
    if !mask.is_c_contiguous() || mask.shape()[1] != n {
        return Err(invalid());
    }
    square(py, core::edge_field(mask.as_slice()?, n, feather))
}

#[pyfunction]
fn wall_foot<'py>(
    py: Python<'py>,
    mask: PyReadonlyArray2<'py, bool>,
    h: PyReadonlyArray2<'py, f64>,
    step: PyReadonlyArray1<'py, f64>,
    kernel: (f64, f64, f64),
    range: (f64, f64),
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let n = mask.shape()[0];
    if !mask.is_c_contiguous()
        || !h.is_c_contiguous()
        || mask.shape()[1] != n
        || h.shape()[0] != h.shape()[1]
    {
        return Err(invalid());
    }
    square(
        py,
        core::foot(
            mask.as_slice()?,
            n,
            h.as_slice()?,
            step.as_slice()?,
            kernel.into(),
            range.into(),
        ),
    )
}

type Vector<'py> = Bound<'py, PyArray1<f64>>;
#[pyfunction]
fn wall_coverage<'py>(
    py: Python<'py>,
    up: PyReadonlyArray1<'py, f64>,
    shelf: f64,
) -> PyResult<Vector<'py>> {
    Ok(up
        .as_slice()?
        .iter()
        .map(|&u| core::coverage(u, shelf))
        .collect::<Vec<_>>()
        .into_pyarray(py))
}

#[pyfunction]
fn wall_offset<'py>(
    py: Python<'py>,
    up: PyReadonlyArray1<'py, f64>,
    step: PyReadonlyArray1<'py, f64>,
    cap: f64,
) -> PyResult<Vector<'py>> {
    let (up, step) = (up.as_slice()?, step.as_slice()?);
    if step.len() != 1 && step.len() != up.len() {
        return Err(invalid());
    }
    Ok(up
        .iter()
        .zip(step.iter().cycle())
        .map(|(&u, &d)| core::offset(u, d, cap))
        .collect::<Vec<_>>()
        .into_pyarray(py))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (steps, up, slope, full, sag, foot, params, sag_is_f32=false))]
fn wall_skin<'py>(
    py: Python<'py>,
    steps: PyReadonlyArray1<'py, u8>,
    up: PyReadonlyArray1<'py, f64>,
    slope: PyReadonlyArray1<'py, f64>,
    full: PyReadonlyArray1<'py, f64>,
    sag: PyReadonlyArray1<'py, f64>,
    foot: PyReadonlyArray1<'py, f64>,
    params: (f64, f64, f64, f64, f64),
    sag_is_f32: bool,
) -> PyResult<(Vector<'py>, Vector<'py>)> {
    let steps = steps.as_slice()?;
    let (up, slope, full, sag, foot) = (
        up.as_slice()?,
        slope.as_slice()?,
        full.as_slice()?,
        sag.as_slice()?,
        foot.as_slice()?,
    );
    if [up, slope, full, sag, foot]
        .iter()
        .any(|v| v.len() != steps.len())
    {
        return Err(invalid());
    }
    let (shelf, grounded, dive, dive_sag, foot_lift) = params;
    let skin = core::Skin {
        shelf,
        grounded,
        dive,
        dive_sag,
        sag_is_f32,
        foot_lift,
    };
    let (weight, lift): (Vec<_>, Vec<_>) = steps
        .iter()
        .enumerate()
        .map(|(i, &s)| skin.vertex(s, up[i], slope[i], full[i], sag[i], foot[i]))
        .unzip();
    Ok((weight.into_pyarray(py), lift.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WALL_FIELD_ABI", 2)?;
    m.add_function(wrap_pyfunction!(wall_edge, m)?)?;
    m.add_function(wrap_pyfunction!(wall_foot, m)?)?;
    m.add_function(wrap_pyfunction!(wall_coverage, m)?)?;
    m.add_function(wrap_pyfunction!(wall_offset, m)?)?;
    m.add_function(wrap_pyfunction!(wall_skin, m)?)?;
    Ok(())
}
