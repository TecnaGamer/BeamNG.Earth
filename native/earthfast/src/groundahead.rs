//! Both projections of the altitude rule. groundahead.py asks the DEM between
//! them: a sample may wait for a download, and no Rust frame may be on that
//! thread then (tests/test_exit_network.py).
mod core;

use numpy::{AllowTypeChange, IntoPyArray, PyArray1, PyArrayLikeDyn, PyReadonlyArray1};
use pyo3::{exceptions::PyValueError, prelude::*};

fn basis(frame: &Bound<'_, PyAny>) -> PyResult<core::Frame> {
    let (origin, rot) = crate::frame_of(
        &frame.getattr("origin")?.extract()?,
        &frame.getattr("rot")?.extract()?,
    )?;
    Ok(core::Frame { origin, rot })
}

type Points<'py> = (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>);

/// The (lat, lon) sample points along the path, each with its 3x3 cross.
#[pyfunction]
fn path<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    x: f64,
    y: f64,
    vx: f64,
    vy: f64,
) -> PyResult<Points<'py>> {
    let basis = basis(frame)?;
    let (lat, lon) = py
        .detach(|| basis.path(x, y, vx, vy))
        .ok_or_else(|| PyValueError::new_err("arange: cannot compute length"))?;
    Ok((lat.into_pyarray(py), lon.into_pyarray(py)))
}

/// The highest of the sampled heights in the frame's z, + MARGIN.
#[pyfunction]
fn highest(
    py: Python<'_>,
    frame: &Bound<'_, PyAny>,
    lat: PyReadonlyArray1<'_, f64>,
    lon: PyReadonlyArray1<'_, f64>,
    heights: PyArrayLikeDyn<'_, f64, AllowTypeChange>,
) -> PyResult<f64> {
    let basis = basis(frame)?;
    let h = heights.as_array();
    let (la, lo) = (lat.as_slice()?, lon.as_slice()?);
    let contiguous;
    let hs = if let Some(s) = h.as_slice() {
        s
    } else {
        contiguous = h.iter().copied().collect::<Vec<_>>();
        &contiguous
    };
    py.detach(|| basis.highest(la, lo, hs))
        .ok_or_else(|| PyValueError::new_err("ground ahead: elevation samples differ in length"))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let g = PyModule::new(m.py(), "groundahead")?;
    g.add("ZOOM", core::ZOOM)?;
    g.add("MARGIN", core::MARGIN)?;
    g.add_function(wrap_pyfunction!(path, &g)?)?;
    g.add_function(wrap_pyfunction!(highest, &g)?)?;
    m.add_submodule(&g)?;
    m.add("GROUND_AHEAD_ABI", 1)
}
