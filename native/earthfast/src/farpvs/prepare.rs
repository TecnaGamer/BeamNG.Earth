//! NumPy adapter for the far field's terrain maps and reachable views.
pub(super) mod core;
use self::core::{Ring, Slopes};
use numpy::{
    ndarray::Array2, Element, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Grid<'py, T> = Bound<'py, PyArray2<T>>;
type Pair<'py> = (
    PyReadonlyArray2<'py, f32>,
    PyReadonlyArray2<'py, f32>,
    f64,
    f64,
    f64,
);
fn error() -> PyErr {
    PyValueError::new_err("far visibility: invalid ring, grid or packed bitmap shape")
}

fn array<T: Element>(py: Python<'_>, data: Vec<T>, shape: (usize, usize)) -> PyResult<Grid<'_, T>> {
    Ok(Array2::from_shape_vec(shape, data)
        .map_err(|_| error())?
        .into_pyarray(py))
}

#[pyfunction]
#[allow(clippy::type_complexity)]
fn far_pvs_raster<'py>(
    py: Python<'py>,
    samples: PyReadonlyArray2<'_, f32>,
    cell: f64,
    pad: f32,
    rules: (bool, f32, f32, f32),
) -> PyResult<(Grid<'py, f32>, Grid<'py, f32>, Grid<'py, f32>)> {
    let n = samples.shape()[0];
    if samples.shape()[1] != n || !samples.is_c_contiguous() {
        return Err(error());
    }
    let a = samples.as_slice()?;
    let slope = Slopes {
        relief: rules.0,
        safety: rules.1,
        floor: rules.2,
        cap: rules.3,
    };
    let (lo, hi, sl) = py.detach(|| core::raster(a, n, cell, pad, slope, libm::hypot));
    Ok((
        array(py, lo, (n, n))?,
        array(py, hi, (n, n))?,
        array(py, sl, (n, n))?,
    ))
}

fn borrowed<'a>(pairs: &'a [Pair<'_>]) -> PyResult<Vec<Ring<'a>>> {
    pairs
        .iter()
        .map(|(lo, hi, x0, y0, cell)| {
            let n = lo.shape()[0];
            if lo.shape() != [n, n]
                || hi.shape() != [n, n]
                || !lo.is_c_contiguous()
                || !hi.is_c_contiguous()
            {
                return Err(error());
            }
            Ok(Ring {
                lo: lo.as_slice()?,
                hi: hi.as_slice()?,
                n,
                x0: *x0,
                y0: *y0,
                cell: *cell,
            })
        })
        .collect()
}

#[pyfunction]
fn far_pvs_reachable(
    py: Python<'_>,
    rings: Vec<Pair<'_>>,
    region: (f64, f64, f64),
    player: (f64, f64, f64),
    rules: (f64, f64, f64),
) -> PyResult<Vec<(i64, i64)>> {
    let rs = borrowed(&rings)?;
    py.detach(|| core::reachable(&rs, region, player, rules, libm::hypot))
        .ok_or_else(error)
}

#[pyfunction]
fn far_pvs_ground<'py>(
    py: Python<'py>,
    rings: Vec<Pair<'_>>,
    xs: Vec<f64>,
    ys: Vec<f64>,
    high: bool,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    if xs.len() != ys.len() {
        return Err(error());
    }
    let rs = borrowed(&rings)?;
    let values: Vec<f64> = py.detach(|| {
        xs.into_iter()
            .zip(ys)
            .map(|(x, y)| {
                core::ground(&rs, x, y).map_or(f64::NAN, |(lo, hi)| if high { hi } else { lo })
            })
            .collect()
    });
    Ok(values.into_pyarray(py))
}

#[pyfunction]
fn far_pvs_tables<'py>(
    py: Python<'py>,
    views: Vec<Option<Vec<PyReadonlyArray1<'_, u8>>>>,
    shapes: Vec<(usize, usize)>,
) -> PyResult<(usize, Vec<Grid<'py, i32>>)> {
    let rows: Vec<Vec<&[u8]>> = views
        .iter()
        .flatten()
        .map(|v| {
            v.iter()
                .map(|a| Ok(a.as_slice()?))
                .collect::<PyResult<Vec<_>>>()
        })
        .collect::<PyResult<_>>()?;
    let tables = py
        .detach(|| core::area_tables(&rows, &shapes))
        .ok_or_else(error)?;
    let out = tables
        .into_iter()
        .zip(shapes)
        .map(|(a, (h, w))| array(py, a, (h + 1, w + 1)))
        .collect::<PyResult<_>>()?;
    Ok((rows.len(), out))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    super::bridge::register(m)?;
    m.add("FAR_VISIBILITY_ABI", 1)?;
    super::camera_api::register(m)?;
    m.add_function(wrap_pyfunction!(far_pvs_raster, m)?)?;
    m.add_function(wrap_pyfunction!(far_pvs_reachable, m)?)?;
    m.add_function(wrap_pyfunction!(far_pvs_ground, m)?)?;
    m.add_function(wrap_pyfunction!(far_pvs_tables, m)?)?;
    super::size_api::register(m)?;
    Ok(())
}
