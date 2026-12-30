//! Transitional array adapter for sign placement. File and cell access stays
//! in the caller. Coordinate buffers are native-endian C-order f64 bytes.
#[path = "../../world-server/src/sign_pavement.rs"]
pub(crate) mod core;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyByteArray, PyBytes},
};

fn doubles(data: &[u8]) -> PyResult<impl Iterator<Item = f64> + '_> {
    if data.len() % 8 != 0 {
        return Err(PyValueError::new_err("expected float64 coordinates"));
    }
    Ok(data
        .chunks_exact(8)
        .map(|x| f64::from_ne_bytes(x.try_into().unwrap())))
}

#[pyfunction]
fn sign_padding(lat: &[u8], margin: f64) -> PyResult<(f64, f64)> {
    Ok(core::padding(doubles(lat)?, margin))
}

#[pyfunction]
fn pavement_rows(py: Python<'_>, cells: Vec<Vec<String>>) -> Vec<(usize, usize)> {
    py.detach(|| core::pavement_rows(&cells))
}

type Source = (usize, Vec<usize>, Vec<usize>, Vec<i32>);
type Packed<'a> = (
    Bound<'a, PyBytes>,
    Vec<usize>,
    Vec<usize>,
    Vec<usize>,
    Bound<'a, PyBytes>,
);
type Arrays = (Vec<u8>, Vec<usize>, Vec<usize>, Vec<usize>, Py<PyByteArray>);

#[pyfunction]
fn sign_features(
    py: Python<'_>,
    cells: Vec<Vec<String>>,
    geometry: Vec<Packed<'_>>,
) -> PyResult<(Vec<String>, Vec<Source>, Arrays)> {
    let mut shapes = Vec::with_capacity(geometry.len());
    for (kind, parts, rings, coordinates, xy) in geometry {
        let xy = xy.as_bytes();
        if xy.len() % 16 != 0 {
            return Err(PyValueError::new_err("expected lon/lat pairs"));
        }
        shapes.push(core::Geometry {
            kind: kind.as_bytes().to_vec(),
            parts,
            rings,
            coordinates,
            points: xy.chunks_exact(16).map(point).collect(),
        });
    }
    let (order, sources, shape) = py.detach(|| {
        let (order, sources) = core::features(&cells);
        let shape = core::geometry(&shapes, &order);
        (order, sources, shape)
    });
    let g = shape.ok_or_else(|| PyValueError::new_err("invalid feature geometry offsets"))?;
    let ids = order
        .into_iter()
        .map(|(c, i)| cells[c][i].clone())
        .collect();
    let groups = sources
        .into_iter()
        .map(|s| (s.cell, s.destinations, s.indices, s.remap))
        .collect();
    Ok((
        ids,
        groups,
        (
            g.kind,
            g.parts,
            g.rings,
            g.coordinates,
            buffer(py, &g.points)?,
        ),
    ))
}

#[pyfunction]
fn sign_rules(
    py: Python<'_>,
    columns: Vec<(Vec<i32>, Vec<i64>)>,
) -> (Vec<i32>, Vec<Vec<usize>>, Vec<usize>) {
    py.detach(|| core::rules(&columns))
}

fn number(data: &[u8]) -> f64 {
    f64::from_ne_bytes(data[..8].try_into().unwrap())
}
fn point(data: &[u8]) -> core::Point {
    [number(data), number(&data[8..])]
}

fn buffer(py: Python<'_>, points: &[core::Point]) -> PyResult<Py<PyByteArray>> {
    Ok(PyByteArray::new_with(py, 16 * points.len(), |bytes| {
        for (dst, v) in bytes.chunks_exact_mut(8).zip(points.iter().flatten()) {
            dst.copy_from_slice(&v.to_ne_bytes());
        }
        Ok(())
    })?
    .unbind())
}

#[pyfunction]
fn pavement_polygon(
    py: Python<'_>,
    line: &[u8],
    columns: usize,
    width: &[u8],
    single: bool,
) -> PyResult<Py<PyByteArray>> {
    let stride = columns
        .checked_mul(8)
        .filter(|&s| s >= 16 && line.len() % s == 0)
        .ok_or_else(|| PyValueError::new_err("expected at least two coordinates per point"))?;
    let widths: Vec<_> = doubles(width)?.collect();
    let rows = line.chunks_exact(stride);
    let axes = (columns == 5).then(|| rows.clone().map(|r| point(&r[24..])).collect::<Vec<_>>());
    let points: Vec<_> = rows.map(point).collect();
    let poly = core::polygon(&points, axes.as_deref(), &widths, single).ok_or_else(|| {
        PyValueError::new_err(format!(
            "operands could not be broadcast together with shapes ({},2) ({},1) ",
            points.len(),
            widths.len()
        ))
    })?;
    buffer(py, &poly)
}

#[pyfunction]
fn pavement_bounds(
    py: Python<'_>,
    polygons: Vec<Bound<'_, PyBytes>>,
) -> PyResult<(Py<PyByteArray>, Py<PyByteArray>)> {
    let mut lo = Vec::with_capacity(polygons.len());
    let mut hi = Vec::with_capacity(polygons.len());
    for p in polygons {
        let data = p.as_bytes();
        if data.len() % 16 != 0 {
            return Err(PyValueError::new_err(
                "expected pairs of float64 coordinates",
            ));
        }
        let (a, b) = core::bounds(data.chunks_exact(16).map(point)).ok_or_else(|| {
            PyValueError::new_err(
                "zero-size array to reduction operation minimum which has no identity",
            )
        })?;
        lo.push(a);
        hi.push(b);
    }
    Ok((buffer(py, &lo)?, buffer(py, &hi)?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SIGN_PAVEMENT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(sign_padding, m)?)?;
    m.add_function(wrap_pyfunction!(pavement_rows, m)?)?;
    m.add_function(wrap_pyfunction!(sign_features, m)?)?;
    m.add_function(wrap_pyfunction!(sign_rules, m)?)?;
    m.add_function(wrap_pyfunction!(pavement_polygon, m)?)?;
    m.add_function(wrap_pyfunction!(pavement_bounds, m)?)?;
    Ok(())
}
