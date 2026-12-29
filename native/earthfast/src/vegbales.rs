//! NumPy adapters for crop polygons, vegetation masks and bale item columns.
mod core;
mod geometry;
use core::{Cell, Mask, Point, Rules};
use geometry::Harvest;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PySlice};
use std::collections::HashSet;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEG_BALES_ABI", 1)?;
    m.add_class::<VegFieldRings>()?;
    m.add_function(wrap_pyfunction!(veg_blocked_at, m)?)?;
    m.add_function(wrap_pyfunction!(veg_bales, m)?)
}

fn points(a: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<Point>> {
    if a.shape()[1] < 2 {
        return Err(PyValueError::new_err("expected coordinate pairs"));
    }
    Ok(a.as_array()
        .rows()
        .into_iter()
        .map(|row| [row[0], row[1]])
        .collect())
}

#[pyclass(module = "earthfast")]
struct VegFieldRings {
    minimum: f64,
    seen: HashSet<String>,
}

type Field<'py> = (Bound<'py, PyArray2<f64>>, Bound<'py, PyAny>, f64);

#[pymethods]
impl VegFieldRings {
    #[new]
    fn new(minimum: f64) -> Self {
        Self {
            minimum,
            seen: HashSet::new(),
        }
    }

    fn read<'py>(
        &mut self,
        py: Python<'py>,
        fid: &Bound<'py, PyAny>,
        i: i64,
        parts: &Bound<'py, PyAny>,
        asarray: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Field<'py>>> {
        // Claim even an empty first copy before looking up parts. Loading
        // eagerly would also fetch fields never consumed by the generator.
        if !self.seen.insert(fid.str()?.to_string()) {
            return Ok(None);
        }
        let parts = parts.call1((i,))?;
        if !parts.is_truthy()? {
            return Ok(None);
        }
        let rings = parts.get_item(0)?;
        if !rings.is_truthy()? {
            return Ok(None);
        }
        let outer = rings.get_item(0)?;
        if outer.len()? < 3 {
            return Ok(None);
        }
        let ring = asarray.call1((outer, "float64"))?;
        let Some((xy, area)) = geometry::prepare(points(&ring.extract()?)?, self.minimum) else {
            return Ok(None);
        };
        let array = Array2::from_shape_fn((xy.len(), 2), |(j, k)| xy[j][k]);
        let holes = rings.get_item(PySlice::new(py, 1, isize::MAX, 1))?;
        Ok(Some((array.into_pyarray(py), holes, area)))
    }
}

fn mask<'a>(blocked: &'a PyReadonlyArray2<'_, bool>, geo: [f64; 4]) -> PyResult<Mask<'a>> {
    if !blocked.is_c_contiguous() {
        return Err(PyValueError::new_err(
            "expected a row-major vegetation mask",
        ));
    }
    Ok(Mask {
        data: blocked.as_slice()?,
        width: blocked.shape()[1],
        geo,
    })
}

#[pyfunction]
fn veg_blocked_at<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    blocked: PyReadonlyArray2<'py, bool>,
    geo: [f64; 4],
) -> PyResult<Bound<'py, PyArray1<bool>>> {
    if xy.shape()[1] < 2 {
        return Err(PyValueError::new_err("expected coordinate pairs"));
    }
    let grid = mask(&blocked, geo)?;
    let hits = xy
        .as_array()
        .rows()
        .into_iter()
        .map(|p| grid.blocked([p[0], p[1]]))
        .collect::<Vec<_>>();
    Ok(hits.into_pyarray(py))
}

type Column<'py, T> = Bound<'py, PyArray1<T>>;
type Items<'py> = (
    Column<'py, f64>,
    Column<'py, f64>,
    Column<'py, f32>,
    Column<'py, u8>,
    Column<'py, f32>,
    Column<'py, f32>,
);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_bales<'py>(
    py: Python<'py>,
    fields: &Bound<'py, PyAny>,
    blocked: Option<PyReadonlyArray2<'py, bool>>,
    geo: Option<[f64; 4]>,
    bounds: Option<[f64; 4]>,
    layout: [f64; 6],
    selection: [f64; 3],
    cap: usize,
) -> PyResult<Option<Items<'py>>> {
    let [along, across, edge, jitter, height, window_deg] = layout;
    let [share, keep, max_area] = selection;
    if !(along > 0. && across > 0. && (0.0..=180.).contains(&window_deg)) {
        return Err(PyValueError::new_err(
            "invalid windrow spacing or axis window",
        ));
    }
    let rules = Rules {
        along,
        across,
        edge,
        jitter,
        height,
        window_deg,
        share,
        keep,
        max_area,
    };
    let grid = match (blocked.as_ref(), geo) {
        (Some(m), Some(g)) => Some(mask(m, g)?),
        (None, _) => None,
        (Some(m), None) if !m.as_slice()?.contains(&true) => None,
        _ => return Err(PyValueError::new_err("missing vegetation mask grid")),
    };
    let mut cell = Cell::new(cap, grid, bounds);
    for row in fields.try_iter()? {
        let row = row?;
        let (id, xy, holes, area, groups): (_, PyReadonlyArray2<'_, f64>, Bound<'_, PyAny>, _, _) =
            row.extract()?;
        let Some(harvest) = Harvest::select(points(&xy)?, area, id, groups, &rules) else {
            continue;
        };
        let holes = holes
            .try_iter()?
            .map(|h| points(&h?.extract()?))
            .collect::<PyResult<_>>()?;
        py.detach(|| harvest.place(holes, &rules, &mut cell));
    }
    let items = cell.finish();
    if items.is_empty() {
        return Ok(None);
    }
    macro_rules! column {
        ($($expr:tt)+) => {
            items.iter().map(|item|item.$($expr)+).collect::<Vec<_>>().into_pyarray(py)
        }
    }
    Ok(Some((
        column!(point[0]),
        column!(point[1]),
        column!(height),
        column!(group),
        column!(rank),
        column!(yaw),
    )))
}
