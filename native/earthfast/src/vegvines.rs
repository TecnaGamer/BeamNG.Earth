//! Vineyard adapters. Only the terrain callback needs the interpreter while
//! generating a parcel. Group placement, row filling and ranking run detached.
mod core;
mod geometry;
use crate::dm::Dm;
use core::*;
use geometry::{lonlat, Cell, Config, Fall, Slope};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Grid<'py> = PyReadonlyArray2<'py, f64>;
type Column<'py, T> = Bound<'py, PyArray1<T>>;
type Gradient<'py> = (Column<'py, f64>, f64, Column<'py, f64>, Column<'py, f64>);
type Columns<'py> = (
    Column<'py, f64>,
    Column<'py, f64>,
    Column<'py, f32>,
    Column<'py, u8>,
    Column<'py, f32>,
    Column<'py, f32>,
);

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEG_VINES_ABI", 1)?;
    m.add_class::<Vineyard>()
}

fn points(grid: &Grid<'_>) -> PyResult<Vec<Point>> {
    if grid.shape()[1] != 2 {
        return Err(PyValueError::new_err(
            "expected two vineyard coordinate columns",
        ));
    }
    Ok(grid
        .as_array()
        .rows()
        .into_iter()
        .map(|p| [p[0], p[1]])
        .collect())
}
fn field(xy: Grid<'_>, holes: Vec<Grid<'_>>) -> PyResult<Field> {
    let outer = Ring::new(points(&xy)?);
    let holes = holes
        .iter()
        .map(|h| points(h).map(Ring::new))
        .collect::<PyResult<_>>()?;
    Ok(Field { outer, holes })
}

fn mask<'a>(
    blocked: Option<&'a PyReadonlyArray2<'_, bool>>,
    geo: Option<Bounds>,
) -> PyResult<Option<Mask<'a>>> {
    match (blocked, geo) {
        (None, None) => Ok(None),
        (Some(m), None) if !m.as_slice()?.contains(&true) => Ok(None),
        (Some(m), Some(geo)) if m.is_c_contiguous() => Ok(Some(Mask {
            data: m.as_slice()?,
            cols: m.shape()[1],
            geo,
        })),
        _ => Err(PyValueError::new_err(
            "expected row-major vineyard mask and grid",
        )),
    }
}

#[pyclass(frozen, module = "earthfast")]
struct Vineyard {
    cfg: Config,
}

impl Vineyard {
    fn fall(
        &self,
        py: Python<'_>,
        field: &Field,
        area: f64,
        sec: f64,
        cb: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Option<Fall>> {
        let Some(cb) = cb else { return Ok(None) };
        let Some((lat, lon)) = py.detach(|| self.cfg.slope.queries(field, area, sec)) else {
            return Ok(None);
        };
        let n = lat.len();
        let result = cb.call1((lat.into_pyarray(py), lon.into_pyarray(py)))?;
        if result.is_none() {
            return Ok(None);
        }
        let values = result.extract::<PyReadonlyArray1<'_, f64>>()?;
        let z = values.as_slice()?;
        if z.len() != n {
            return Err(PyValueError::new_err(format!(
                "cannot reshape array of size {} into shape (4,{})",
                z.len(),
                n / 4
            )));
        }
        Ok(Some(self.cfg.slope.fall(z)))
    }
}

#[pymethods]
impl Vineyard {
    #[new]
    fn new(
        sizes: [f64; 5],
        fill: (f64, f64, f64, usize),
        terrain: (f64, usize, f64, f64, f64, f64, f64),
        groups: [u8; 2],
        limit: usize,
        height: f64,
    ) -> PyResult<Self> {
        let [along, across, join, row, segment] = sizes;
        let (fill_step, fill_min, fill_over, max_samples) = fill;
        let (spacing, samples, distance, threshold, snap, edge, pct) = terrain;
        if !(along > join
            && across > 0.
            && row > 0.
            && segment > 0.
            && fill_step > 0.
            && max_samples > 0
            && spacing > 0.
            && samples > 0
            && distance > 0.
            && (0.0..=90.).contains(&edge)
            && (0.0..=100.).contains(&pct))
        {
            return Err(PyValueError::new_err(
                "invalid vineyard sampling configuration",
            ));
        }
        let layout = Layout {
            along,
            across,
            join,
            row,
            segment,
            fill_step,
            fill_min,
            fill_over,
            max_samples,
        };
        let slope = Slope {
            spacing,
            samples,
            distance,
            threshold,
            snap,
            edge,
            pct,
        };
        Ok(Self {
            cfg: Config {
                layout,
                slope,
                groups,
                limit,
                height,
            },
        })
    }

    fn canonical(&self, u: Point) -> Point {
        core::canonical(u)
    }
    fn run_cos(&self, slope: f64) -> f64 {
        core::run_cos(slope)
    }

    fn fall_axis<'py>(
        &self,
        py: Python<'py>,
        xy: Grid<'py>,
        holes: Vec<Grid<'py>>,
        area: f64,
        sec: f64,
        cb: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Option<Gradient<'py>>> {
        let field = field(xy, holes)?;
        Ok(self.fall(py, &field, area, sec, cb)?.map(|f| {
            (
                f.axis.to_vec().into_pyarray(py),
                f.slope,
                f.east.into_pyarray(py),
                f.north.into_pyarray(py),
            )
        }))
    }
    fn row_axis<'py>(
        &self,
        py: Python<'py>,
        xy: Grid<'py>,
        holes: Vec<Grid<'py>>,
        area: f64,
        sec: f64,
        cb: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<(Column<'py, f64>, f64)> {
        let field = field(xy, holes)?;
        let fall = self.fall(py, &field, area, sec, cb)?;
        let (u, s) = self.cfg.slope.axis(&field, fall);
        Ok((u.to_vec().into_pyarray(py), s))
    }

    #[allow(clippy::too_many_arguments)]
    fn fill<'py>(
        &self,
        py: Python<'py>,
        xy: Grid<'py>,
        boundary: Grid<'py>,
        holes: Vec<Grid<'py>>,
        u: Point,
        phase: f64,
        groups: Grid<'py>,
        sec: f64,
        pitch: f64,
        blocked: Option<PyReadonlyArray2<'py, bool>>,
        geo: Option<Bounds>,
    ) -> PyResult<Bound<'py, PyArray2<f64>>> {
        if !(sec > 0. && pitch > 0.) {
            return Err(PyValueError::new_err("invalid row scale"));
        }
        let extent = points(&xy)?;
        let field = field(boundary, holes)?;
        let mask = mask(blocked.as_ref(), geo)?;
        let groups = points(&groups)?;
        let rows = Rows {
            layout: self.cfg.layout,
            extent: &extent,
            field: &field,
            mask: mask.as_ref(),
            u,
            phase,
            sec,
            pitch,
        };
        let mut out = Vec::new();
        py.detach(|| rows.fill(&groups, |p| out.extend_from_slice(&p)));
        Ok(Array2::from_shape_vec((out.len() / 2, 2), out)
            .map_err(|e| PyValueError::new_err(e.to_string()))?
            .into_pyarray(py))
    }

    fn plant<'py>(
        &self,
        py: Python<'py>,
        fields: &Bound<'py, PyAny>,
        blocked: Option<PyReadonlyArray2<'py, bool>>,
        geo: Option<Bounds>,
        bounds: Option<Bounds>,
        cb: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Option<Columns<'py>>> {
        let mask = mask(blocked.as_ref(), geo)?;
        let mut cell = Cell::default();
        for item in fields.try_iter()? {
            let (key, xy, holes, area) = item?.extract::<(u64, Grid<'_>, Vec<Grid<'_>>, f64)>()?;
            let field = field(xy, holes)?;
            if field.outer.points.len() < 3 {
                continue;
            }
            let lat = lonlat(field.outer.points[0])[1];
            let sec = 1. / lat.to_radians().dcos().max(0.05);
            let fall = self.fall(py, &field, area, sec, cb)?;
            py.detach(|| {
                self.cfg
                    .plant(&field, sec, fall, key, mask.as_ref(), bounds, &mut cell)
            });
        }
        let items = cell.finish(self.cfg.limit);
        let n = items.len();
        if n == 0 {
            return Ok(None);
        }
        let (mut x, mut y, mut h, mut g, mut rank, mut yaw) = (
            Vec::with_capacity(n),
            Vec::with_capacity(n),
            Vec::with_capacity(n),
            Vec::with_capacity(n),
            Vec::with_capacity(n),
            Vec::with_capacity(n),
        );
        for (i, p) in items.into_iter().enumerate() {
            x.push(p.pos[0]);
            y.push(p.pos[1]);
            h.push(self.cfg.final_height(i));
            g.push(p.group);
            rank.push(p.rank);
            yaw.push(p.yaw);
        }
        Ok(Some((
            x.into_pyarray(py),
            y.into_pyarray(py),
            h.into_pyarray(py),
            g.into_pyarray(py),
            rank.into_pyarray(py),
            yaw.into_pyarray(py),
        )))
    }
}
