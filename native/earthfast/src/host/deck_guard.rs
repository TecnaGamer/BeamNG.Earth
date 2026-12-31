//! Temporary deck guard bindings. Copy the worker's in-memory coordinates,
//! then make the joins and the message geometry, without the GIL when they are long (crate::release).
use super::deckspans::{self, Error, Line, Point};
use numpy::{ndarray::Array2, IntoPyArray, PyArray2, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
};

fn error(e: Error) -> PyErr {
    match e {
        Error::EmptyPiece => {
            PyIndexError::new_err("index 0 is out of bounds for axis 0 with size 0")
        }
        Error::NoSegments => PyValueError::new_err(
            "zero-size array to reduction operation minimum which has no identity",
        ),
        Error::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
        Error::Infinity => PyOverflowError::new_err("cannot convert float infinity to integer"),
    }
}

fn line(xy: PyReadonlyArray2<'_, f64>) -> PyResult<Line> {
    let a = xy.as_array();
    if a.ncols() != 2 {
        return Err(PyValueError::new_err(
            "expected bridge points with two coordinates",
        ));
    }
    Ok(a.rows().into_iter().map(|p| [p[0], p[1]]).collect())
}

/// Work of the joins and the message for so many points (a node's lookups, a distance, the rounding: about this many
/// inner-loop steps a point), for crate::release: a few bridges round the car keep the GIL.
fn work(points: usize) -> usize {
    points.saturating_mul(64)
}

type ChainArray<'py> = (Bound<'py, PyArray2<f64>>, u8);
#[pyfunction]
fn deck_chains<'py>(
    py: Python<'py>,
    lines: Vec<PyReadonlyArray2<'py, f64>>,
    quantum: f64,
) -> PyResult<Vec<ChainArray<'py>>> {
    let lines = lines.into_iter().map(line).collect::<PyResult<Vec<_>>>()?;
    let points = lines.iter().map(Vec::len).sum();
    let chains =
        crate::release(py, work(points), move || deckspans::chains(lines, quantum)).map_err(error)?;
    chains
        .into_iter()
        .map(|c| {
            let points = Array2::from_shape_vec((c.points.len(), 2), c.points.into_flattened())
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
            Ok((points.into_pyarray(py), c.abut))
        })
        .collect()
}

#[pyfunction]
fn deck_indices(len: usize, n: isize) -> PyResult<Option<Vec<usize>>> {
    let count = usize::try_from(n).map_err(|_| {
        PyValueError::new_err(format!("Number of samples, {n}, must be non-negative."))
    })?;
    Ok(deckspans::indices(len, count))
}

#[pyfunction]
fn deck_line_dist(xy: PyReadonlyArray2<'_, f64>, x: f64, y: f64) -> PyResult<f64> {
    deckspans::line_dist(&line(xy)?, [x, y]).map_err(error)
}

type Fields = (f64, f64, Vec<Vec<f64>>, Vec<i32>);

#[pyfunction]
fn deck_message(
    py: Python<'_>,
    pieces: Vec<(String, PyReadonlyArray2<'_, f64>)>,
    centre: Point,
    radius: f64,
    quantum: f64,
    max_spans: usize,
    max_points: usize,
) -> PyResult<Fields> {
    let pieces = pieces
        .into_iter()
        .map(|(id, a)| Ok((id, line(a)?)))
        .collect::<PyResult<Vec<_>>>()?;
    let points = pieces.iter().map(|(_, line)| line.len()).sum();
    let msg = crate::release(py, work(points), move || {
        deckspans::message(pieces, centre, radius, quantum, max_spans, max_points)
    })
    .map_err(error)?;
    // Vec<u8> crosses PyO3 as bytes. The mod expects a list of integer flags.
    Ok((
        msg.centre[0],
        msg.centre[1],
        msg.spans,
        msg.abut.into_iter().map(i32::from).collect(),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_SPANS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(deck_chains, m)?)?;
    m.add_function(wrap_pyfunction!(deck_indices, m)?)?;
    m.add_function(wrap_pyfunction!(deck_line_dist, m)?)?;
    m.add_function(wrap_pyfunction!(deck_message, m)?)
}
