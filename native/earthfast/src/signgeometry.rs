//! The Python host supplies immutable, contiguous native-endian f64 rows.
//! Decode one point per step without alignment assumptions or a second copy.
#[path = "../../world-server/src/sign_geometry.rs"]
mod core;
use core::{InvalidOutline, Point};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

fn number(bytes: &[u8]) -> f64 {
    f64::from_ne_bytes(bytes[..8].try_into().unwrap())
}
fn points(bytes: &[u8]) -> PyResult<impl Iterator<Item = Point> + Clone + '_> {
    if bytes.len() % 16 != 0 {
        return Err(PyValueError::new_err(
            "expected pairs of float64 coordinates",
        ));
    }
    Ok(bytes
        .chunks_exact(16)
        .map(|row| [number(row), number(&row[8..])]))
}

#[pyfunction]
fn sign_station(
    py: Python<'_>,
    data: &[u8],
    columns: usize,
    distance: f64,
) -> PyResult<Option<(Vec<f64>, Point, f64)>> {
    let Some(stride) = columns
        .checked_mul(8)
        .filter(|n| *n >= 16 && data.len() % n == 0)
    else {
        return Err(PyValueError::new_err(
            "expected rows with at least two float64 coordinates",
        ));
    };
    Ok(py.detach(|| {
        let rows = data.chunks_exact(stride);
        let s = core::station(rows.map(|row| [number(row), number(&row[8..])]), distance)?;
        let first = &data[s.segment * stride..];
        let at = (0..stride)
            .step_by(8)
            .map(|i| {
                let a = number(&first[i..]);
                let b = number(&first[stride + i..]);
                a + s.fraction * (b - a)
            })
            .collect();
        Some((at, s.axis, s.length))
    }))
}

type Hit = (usize, f64, usize, f64, Point, Point);

#[pyfunction]
fn sign_nearest(py: Python<'_>, q: Point, lines: Vec<Bound<'_, PyBytes>>) -> PyResult<Option<Hit>> {
    let rows = lines
        .iter()
        .map(|b| points(b.as_bytes()))
        .collect::<PyResult<Vec<_>>>()?;
    Ok(py.detach(|| {
        let mut best: Option<Hit> = None;
        for (i, row) in rows.into_iter().enumerate() {
            if let Some(p) = core::project(q, row) {
                if best.is_none_or(|b| p.distance < b.1) {
                    best = Some((i, p.distance, p.segment, p.fraction, p.point, p.axis));
                }
            }
        }
        best
    }))
}

#[pyfunction]
fn sign_on_deck(py: Python<'_>, q: Point, data: &[u8], width: f64, radius: f64) -> PyResult<bool> {
    let path = points(data)?;
    Ok(py.detach(|| core::on_deck(q, path, width, radius)))
}

#[pyfunction]
fn sign_near_rows(
    py: Python<'_>,
    q: Point,
    radius: f64,
    lo: &[u8],
    hi: &[u8],
) -> PyResult<Vec<usize>> {
    if lo.len() != hi.len() {
        return Err(PyValueError::new_err("outline box count mismatch"));
    }
    let boxes = points(lo)?.zip(points(hi)?);
    Ok(py.detach(|| core::near_rows(q, radius, boxes)))
}

#[pyfunction]
fn sign_clear(py: Python<'_>, q: Point, radius: f64, data: &[u8]) -> PyResult<bool> {
    let ring = points(data)?;
    py.detach(|| core::clear(q, radius, ring)).map_err(|err| {
        PyValueError::new_err(match err {
            InvalidOutline::Empty | InvalidOutline::NoEdges => {
                "zero-size array to reduction operation minimum which has no identity"
            }
        })
    })
}

#[pyfunction]
fn sign_spans(
    py: Python<'_>,
    data: &[u8],
    at: Point,
    travel: Point,
    outward: Point,
) -> PyResult<Vec<(f64, f64)>> {
    let ring = points(data)?;
    Ok(py.detach(|| core::spans(ring, at, travel, outward)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SIGN_GEOMETRY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(sign_station, m)?)?;
    m.add_function(wrap_pyfunction!(sign_nearest, m)?)?;
    m.add_function(wrap_pyfunction!(sign_on_deck, m)?)?;
    m.add_function(wrap_pyfunction!(sign_near_rows, m)?)?;
    m.add_function(wrap_pyfunction!(sign_clear, m)?)?;
    m.add_function(wrap_pyfunction!(sign_spans, m)?)
}
