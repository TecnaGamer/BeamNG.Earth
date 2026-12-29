//! The Python DEM provider remains the only callback between projections.
mod core;

use numpy::{AllowTypeChange, IntoPyArray, PyArrayLikeDyn, PyArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn highest(
    py: Python<'_>,
    dem: &Bound<'_, PyAny>,
    frame: &Bound<'_, PyAny>,
    x: f64,
    y: f64,
    vx: f64,
    vy: f64,
) -> PyResult<f64> {
    let (origin, rot) = crate::frame_of(
        &frame.getattr("origin")?.extract()?,
        &frame.getattr("rot")?.extract()?,
    )?;
    let basis = core::Frame { origin, rot };
    let (lat, lon) = py
        .detach(|| basis.path(x, y, vx, vy))
        .ok_or_else(|| PyValueError::new_err("arange: cannot compute length"))?;
    let (lat, lon) = (lat.into_pyarray(py), lon.into_pyarray(py));
    let sampled = dem.call_method1("sample", (&lat, &lon, core::ZOOM))?;
    let heights: PyArrayLikeDyn<'_, f64, AllowTypeChange> = sampled.extract()?;
    let h = heights.as_array();
    let (la, lo) = (lat.readonly(), lon.readonly());
    let (la, lo) = (la.as_slice()?, lo.as_slice()?);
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
    g.add_function(wrap_pyfunction!(highest, &g)?)?;
    m.add_submodule(&g)?;
    m.add("GROUND_AHEAD_ABI", 1)
}
