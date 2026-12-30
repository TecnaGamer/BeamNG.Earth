//! Resampling, smoothing and confluences of river centrelines. The callers
//! ask the terrain and outline providers from Python: those may download.
mod core;
use self::core::{Channel, Point};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type XY<'py> = PyReadonlyArray2<'py, f64>;
type Coords<'py> = Bound<'py, PyArray2<f64>>;
type Heights<'py> = Bound<'py, PyArray1<f64>>;
type Mask<'py> = Bound<'py, PyArray1<bool>>;
type ChannelInput<'py> = (String, Vec<String>, XY<'py>, PyReadonlyArray1<'py, f64>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid river geometry")
}

fn points<'a>(a: &'a XY<'_>) -> PyResult<&'a [Point]> {
    if a.shape()[1] != 2 || !a.is_c_contiguous() {
        return Err(invalid());
    }
    Ok(a.as_slice()?.as_chunks::<2>().0)
}

fn array(py: Python<'_>, p: Vec<Point>) -> PyResult<Coords<'_>> {
    Ok(Array2::from_shape_vec((p.len(), 2), p.into_flattened())
        .map_err(|_| invalid())?
        .into_pyarray(py))
}

#[pyfunction]
fn river_resample<'py>(
    py: Python<'py>,
    xy: XY<'py>,
    step: f64,
) -> PyResult<(Coords<'py>, Heights<'py>)> {
    let p = points(&xy)?;
    let (q, at) = py
        .detach(|| core::resample(p, step, libm::hypot, crate::dm::interp))
        .ok_or_else(invalid)?;
    Ok((array(py, q)?, at.into_pyarray(py)))
}

#[pyfunction]
fn river_smooth<'py>(
    py: Python<'py>,
    v: PyReadonlyArray1<'py, f64>,
    window: usize,
    average: usize,
) -> PyResult<Heights<'py>> {
    if window == 0 || average == 0 {
        return Err(invalid());
    }
    let data = v.as_slice()?;
    Ok(py
        .detach(|| core::smooth(data, window, average))
        .into_pyarray(py))
}

#[pyfunction]
fn river_confluences<'py>(
    py: Python<'py>,
    rivers: Vec<ChannelInput<'py>>,
) -> PyResult<Vec<Mask<'py>>> {
    let channels = rivers
        .iter()
        .map(|(kind, ids, xy, w)| {
            let kind = match kind.as_str() {
                "river" => 0,
                "canal" => 1,
                "stream" => 2,
                _ => return Err(invalid()),
            };
            let centres = points(xy)?;
            let widths = w.as_slice()?;
            if widths.len() != centres.len() {
                return Err(invalid());
            }
            Ok(Channel {
                kind,
                ids,
                centres,
                widths,
            })
        })
        .collect::<PyResult<Vec<_>>>()?;
    let masks = py.detach(|| core::confluences(&channels, libm::hypot));
    Ok(masks.into_iter().map(|v| v.into_pyarray(py)).collect())
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RIVER_LINES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(river_resample, m)?)?;
    m.add_function(wrap_pyfunction!(river_smooth, m)?)?;
    m.add_function(wrap_pyfunction!(river_confluences, m)?)
}
