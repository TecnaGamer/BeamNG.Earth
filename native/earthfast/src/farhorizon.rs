//! The DEM provider and shared tile cache are Python objects. Plan the
//! projection and reduce the completed mosaic without holding the GIL.
mod core;
use self::core::{Plan, Settings};
use numpy::{
    ndarray::Array2, AllowTypeChange, IntoPyArray, PyArray1, PyArray2, PyArrayLike2,
    PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Grid<'py> = Bound<'py, PyArray2<f64>>;
type Mosaic<'py> = (i64, i64, i64, Grid<'py>);

fn bad_input() -> PyErr {
    PyValueError::new_err("invalid horizon grid dimensions")
}

fn array(py: Python<'_>, a: Vec<f64>, height: usize, width: usize) -> PyResult<Grid<'_>> {
    Ok(Array2::from_shape_vec((height, width), a)
        .map_err(|_| bad_input())?
        .into_pyarray(py))
}

#[inline]
fn project(lat: f64, limit: f64) -> f64 {
    core::merc_y(lat, limit, libm::tan, libm::asinh)
}

#[pyfunction]
fn far_horizon_pixels<'py>(
    py: Python<'py>,
    lat: PyReadonlyArray1<'_, f64>,
    lon: PyReadonlyArray1<'_, f64>,
    width: f64,
    limit: f64,
) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let (lat, lon) = (lat.as_slice()?, lon.as_slice()?);
    let (x, y) = py.detach(|| {
        let x: Vec<_> = lon.iter().map(|&ln| core::merc_x(ln) * width).collect();
        let y: Vec<_> = lat.iter().map(|&la| project(la, limit) * width).collect();
        (x, y)
    });
    Ok((x.into_pyarray(py), y.into_pyarray(py)))
}

#[pyfunction]
#[allow(clippy::type_complexity)]
fn far_horizon_grid<'py>(
    py: Python<'py>,
    lat: PyReadonlyArray2<'_, f64>,
    lon: PyReadonlyArray2<'_, f64>,
    dem: &Bound<'_, PyAny>,
    cache: Option<&Bound<'_, PyAny>>,
    read: &Bound<'_, PyAny>,
    settings: (u32, u32, u32, i64, f64),
) -> PyResult<(Grid<'py>, u32, Mosaic<'py>)> {
    let (zoom, tile, block, max_tiles, limit) = settings;
    let n = lat.shape()[0];
    if n % 2 == 0
        || lat.shape() != [n, n]
        || lon.shape() != [n, n]
        || !lat.is_c_contiguous()
        || !lon.is_c_contiguous()
    {
        return Err(bad_input());
    }
    let (lat, lon) = (lat.as_slice()?, lon.as_slice()?);
    let cfg = Settings {
        zoom,
        tile,
        block,
        max_tiles,
    };
    let plan = py
        .detach(|| Plan::new(lat, lon, n / 2, cfg, |la| project(la, limit)))
        .ok_or_else(bad_input)?;
    let mut m = plan.mosaic().ok_or_else(bad_input)?;
    // Visit in raster order, including duplicate wrapped keys at the seam.
    // A callback can fill the cache, so repeat the lookup after prefetch.
    let mut todo = Vec::new();
    for &(z, x, y) in &plan.keys {
        if let Some(c) = cache {
            if c.contains((z, x, y, block))? {
                continue;
            }
        }
        todo.push((z, x, y));
    }
    if !todo.is_empty() && dem.hasattr("tiles")? {
        dem.call_method1("tiles", (todo,))?;
    }
    for (k, &(z, x, y)) in plan.keys.iter().enumerate() {
        let key = (z, x, y, block);
        let cached = cache
            .map(|c| c.call_method1("get", (key,)))
            .transpose()?
            .filter(|a| !a.is_none());
        let a = if let Some(v) = cached {
            v
        } else {
            let v = read.call1((dem, z, x, y, block))?;
            if let Some(c) = cache {
                c.set_item(key, &v)?;
            }
            v
        };
        let shape = [plan.nb, plan.nb];
        if let Ok(tile) = a.extract::<PyReadonlyArray2<'_, f32>>() {
            if tile.shape() != shape {
                return Err(bad_input());
            }
            plan.place(&mut m, k, tile.as_array().iter().map(|&x| f64::from(x)));
        } else {
            let tile = a.extract::<PyArrayLike2<'_, f64, AllowTypeChange>>()?;
            if tile.shape() != shape {
                return Err(bad_input());
            }
            plan.place(&mut m, k, tile.as_array().iter().copied());
        }
    }
    let base = py.detach(|| plan.maxima(&m));
    let bz = i64::from(plan.zoom) + libm::log2(plan.nb as f64).round_ties_even() as i64;
    Ok((
        array(py, base, plan.side, plan.side)?,
        plan.zoom,
        (
            bz,
            plan.origin.0,
            plan.origin.1,
            array(py, m, plan.height, plan.width)?,
        ),
    ))
}

#[pyfunction]
fn far_horizon_levels<'py>(
    py: Python<'py>,
    base: PyReadonlyArray2<'_, f64>,
    half: f64,
    cell: f64,
    levels: u32,
) -> PyResult<(Vec<Grid<'py>>, Bound<'py, PyArray1<f64>>)> {
    let mut side = base.shape()[0];
    let factor = 1_usize.checked_shl(levels).ok_or_else(bad_input)?;
    if base.shape()[1] != side || side as f64 * cell != 2. * half || side % factor != 0 {
        return Err(PyValueError::new_err(
            "the grid must cover [-half, half]² in whole L10 nodes",
        ));
    }
    let edges = (0..side)
        .map(|i| (i as f64 - (side / 2) as f64) * cell)
        .collect::<Vec<_>>();
    let view = base.as_array();
    let copies = py.detach(|| {
        let mut result = Vec::new();
        let copy;
        let mut data = if let Some(a) = view.as_slice() {
            a
        } else {
            copy = view.iter().copied().collect::<Vec<_>>();
            &copy
        };
        let mut n = side;
        for _ in 0..levels {
            let next = core::coarser(data, n);
            result.push(next);
            data = result.last().unwrap();
            n /= 2;
        }
        result
    });
    let mut grids = Vec::with_capacity(copies.len());
    for data in copies {
        side /= 2;
        grids.push(array(py, data, side, side)?);
    }
    Ok((grids, edges.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_HORIZON_ABI", 1)?;
    m.add_function(wrap_pyfunction!(far_horizon_pixels, m)?)?;
    m.add_function(wrap_pyfunction!(far_horizon_grid, m)?)?;
    m.add_function(wrap_pyfunction!(far_horizon_levels, m)?)?;
    Ok(())
}
