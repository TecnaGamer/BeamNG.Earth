//! Plan the projection and reduce the completed mosaic without holding the
//! GIL. The caller fetches the plan's tiles between the two (downloads: no
//! Rust frame may wait for one, test_exit_network.py).
mod core;
pub(crate) mod sight;
use self::core::{Plan, Settings};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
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

/// An anchor's DEM tiles (keys, in raster order, a wrapped one twice) and the grid from their block maxima.
#[pyclass(frozen)]
struct FarHorizonPlan {
    plan: Plan,
}

#[pymethods]
impl FarHorizonPlan {
    #[getter]
    fn keys(&self) -> Vec<core::Key> {
        self.plan.keys.clone()
    }

    /// (base, zoom, (mosaic zoom, x0, y0, mosaic)) from the keys' block maxima, in the keys' order.
    fn grid<'py>(
        &self,
        py: Python<'py>,
        tiles: Vec<Bound<'py, PyAny>>,
    ) -> PyResult<(Grid<'py>, u32, Mosaic<'py>)> {
        let plan = &self.plan;
        if tiles.len() != plan.keys.len() {
            return Err(bad_input());
        }
        let mut m = plan.mosaic().ok_or_else(bad_input)?;
        let shape = [plan.nb, plan.nb];
        for (k, a) in tiles.iter().enumerate() {
            let tile = a.extract::<PyReadonlyArray2<'_, f64>>()?;
            if tile.shape() != shape {
                return Err(bad_input());
            }
            plan.place(&mut m, k, tile.as_array().iter().copied());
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
}

#[pyfunction]
fn far_horizon_plan(
    py: Python<'_>,
    lat: PyReadonlyArray2<'_, f64>,
    lon: PyReadonlyArray2<'_, f64>,
    settings: (u32, u32, u32, i64, f64),
) -> PyResult<FarHorizonPlan> {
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
    Ok(FarHorizonPlan { plan })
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

#[pyfunction]
fn far_horizon_distance(height: f64, radius: f64) -> PyResult<f64> {
    let distance = sight::distance(height, radius);
    if distance.is_nan() && radius < 0. && height > 0. {
        return Err(PyValueError::new_err("math domain error"));
    }
    Ok(distance)
}

#[pyfunction]
fn far_horizon_extent(
    eye: f64,
    margin: f64,
    radius: f64,
    top: f64,
    cap: f64,
    root: f64,
) -> PyResult<f64> {
    let extent = sight::extent(eye, margin, radius, top, cap, root);
    if extent.is_nan() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    if extent.is_infinite() {
        return Err(pyo3::exceptions::PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    Ok(extent)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_SIGHT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(far_horizon_distance, m)?)?;
    m.add_function(wrap_pyfunction!(far_horizon_extent, m)?)?;
    m.add("FAR_HORIZON_ABI", 1)?;
    m.add_function(wrap_pyfunction!(far_horizon_pixels, m)?)?;
    m.add_class::<FarHorizonPlan>()?;
    m.add_function(wrap_pyfunction!(far_horizon_plan, m)?)?;
    m.add_function(wrap_pyfunction!(far_horizon_levels, m)?)?;
    Ok(())
}
