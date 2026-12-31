//! Array boundary for the shared near-wall and distant-ledge calculation.
pub mod core;
use numpy::{ndarray::Array2, IntoPyArray, PyArray2, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*};

fn array<T: numpy::Element>(
    py: Python<'_>,
    rows: usize,
    cols: usize,
    values: Vec<T>,
) -> PyResult<Bound<'_, PyArray2<T>>> {
    let a = Array2::from_shape_vec((rows, cols), values)
        .map_err(|_| PyValueError::new_err("invalid rock grid shape"))?;
    Ok(a.into_pyarray(py))
}

fn rises<'py, T: numpy::Element + core::Height>(
    py: Python<'py>,
    h: PyReadonlyArray2<'py, T>,
) -> PyResult<Bound<'py, PyAny>> {
    let shape = h.shape();
    if !h.is_c_contiguous() {
        return Err(PyValueError::new_err("expected row-major heights"));
    }
    let values = core::rises(h.as_slice()?, shape[1]);
    Ok(array(
        py,
        shape[0].saturating_sub(1),
        shape[1].saturating_sub(1),
        values,
    )?
    .into_any())
}

#[pyfunction]
fn rock_rise_squared<'py>(py: Python<'py>, h: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(grid) = h.extract::<PyReadonlyArray2<f64>>() {
        rises(py, grid)
    } else {
        rises(py, h.extract::<PyReadonlyArray2<f32>>()?)
    }
}

#[pyfunction]
fn rock_footprint<'py>(
    py: Python<'py>,
    values: &Bound<'py, PyAny>,
    step: f64,
    halo: (usize, usize, usize),
    seed: Option<PyReadonlyArray2<'py, bool>>,
) -> PyResult<Bound<'py, PyArray2<bool>>> {
    let (shoulder, apron, gap) = halo;
    let halo = core::Halo {
        shoulder,
        apron,
        gap,
    };
    if let Ok(grid) = values.extract::<PyReadonlyArray2<f64>>() {
        mask(py, grid, step, seed, halo)
    } else {
        mask(
            py,
            values.extract::<PyReadonlyArray2<f32>>()?,
            step,
            seed,
            halo,
        )
    }
}

fn mask<'py, T: numpy::Element + core::Height>(
    py: Python<'py>,
    grid: PyReadonlyArray2<'py, T>,
    step: f64,
    seed: Option<PyReadonlyArray2<'py, bool>>,
    halo: core::Halo,
) -> PyResult<Bound<'py, PyArray2<bool>>> {
    if !grid.is_c_contiguous()
        || seed
            .as_ref()
            .is_some_and(|a| !a.is_c_contiguous() || a.shape() != grid.shape())
    {
        return Err(PyValueError::new_err(
            "expected matching row-major rock grids",
        ));
    }
    let seed = seed.as_ref().map(|m| m.as_slice()).transpose()?;
    let mask = core::footprint(
        grid.as_slice()?,
        [grid.shape()[0], grid.shape()[1]],
        step,
        seed,
        halo,
    )
    .ok_or_else(|| PyValueError::new_err("invalid rock mask dimensions"))?;
    array(py, mask.rows, mask.cols, mask.cells)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROCK_MASK_ABI", 1)?;
    m.add_function(wrap_pyfunction!(rock_rise_squared, m)?)?;
    m.add_function(wrap_pyfunction!(rock_footprint, m)?)
}
