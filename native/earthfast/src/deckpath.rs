//! Bridge path adapters. `DeckPath` says where a path needs the ground's height,
//! Python asks the terrain (that can wait for a download), `constrain` turns the
//! answers into the vertical curve's bounds and `project` its heights into parts.
mod core;
use self::core::{End, Ends, Path, Point, Rules};
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::PyDict,
};

fn points(obj: &Bound<'_, PyAny>) -> PyResult<Vec<Point>> {
    let a = match obj.extract::<PyReadonlyArray2<f64>>() {
        Ok(v) if v.is_aligned() => v,
        _ => obj
            .py()
            .import("numpy")?
            .call_method1("require", (obj, "float64", "CA"))?
            .extract()?,
    };
    if !a.is_aligned() || a.shape()[1] < 2 {
        return Err(PyValueError::new_err("expected a deck polyline"));
    }
    Ok(a.as_array().rows().into_iter().map(|v| [v[0], v[1]]).collect())
}

fn heights<'py>(obj: &Bound<'py, PyAny>) -> PyResult<PyReadonlyArray1<'py, f64>> {
    match obj.extract::<PyReadonlyArray1<f64>>() {
        Ok(v) if v.is_aligned() && v.is_c_contiguous() => Ok(v),
        _ => obj
            .py()
            .import("numpy")?
            .call_method1("require", (obj, "float64", "CA"))?
            .extract(),
    }
}

fn matrix<'py>(py: Python<'py>, rows: &[Point]) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let out = PyArray2::<f64>::zeros(py, [rows.len(), 2], false);
    out.readwrite().as_slice_mut()?.copy_from_slice(rows.as_flattened());
    Ok(out)
}

#[pyfunction]
fn deck_simple_path(nodes: usize, edges: Vec<(usize, usize, Bound<'_, PyAny>)>) -> Option<Vec<(usize, bool)>> {
    let edges: Vec<_> = edges.into_iter().map(|(a, b, _)| (a, b)).collect();
    core::simple_path(nodes, &edges)
}

#[pyfunction]
fn deck_path_direction<'py>(
    py: Python<'py>,
    line: &Bound<'py, PyAny>,
    start: bool,
    look: f64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let p = points(line)?;
    if p.is_empty() {
        return Err(PyValueError::new_err("fp and xp are not of the same length."));
    }
    Ok(PyArray1::from_slice(py, &core::direction(p, start, look)))
}

fn radius(crest: &Bound<'_, PyAny>, part: Option<i64>) -> PyResult<Option<f64>> {
    if let Some(k) = part.filter(|_| !crest.is_none()) {
        crest.get_item(k)?.extract()
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn deck_path_crest(info: &Bound<'_, PyDict>, crest: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
    if crest.is_none() {
        return Ok(None);
    }
    let mut parts = Vec::with_capacity(info.len());
    for (k, v) in info.iter() {
        parts.push((k.extract()?, v.get_item(2)?.get_item(-1)?.extract()?));
    }
    radius(crest, core::longest(parts.into_iter()))
}

type Config = (f64, f64, f64, f64, f64, f64);
type Column<'py> = Bound<'py, PyArray1<f64>>;
/// The grid's stations, the heights asked there, the caps, both ends' (z, grade).
type Bounds<'py> = (Column<'py>, Column<'py>, Column<'py>, End, End);

#[pyclass]
struct DeckPath {
    path: Path,
    order: Vec<(i64, bool)>,
}

/// None for a path shorter than a metre.
#[pyfunction]
fn deck_path(
    py: Python<'_>,
    lines: &Bound<'_, PyAny>,
    order: Vec<(i64, bool)>,
    step: f64,
) -> PyResult<Option<DeckPath>> {
    let mut input = Vec::with_capacity(order.len());
    for &(k, r) in &order {
        input.push((k, r, points(&lines.get_item(k)?)?));
    }
    let path = py.detach(|| Path::make(input, step)).map_err(|msg| {
        if msg == "cannot convert float infinity to integer" {
            PyOverflowError::new_err(msg)
        } else {
            PyValueError::new_err(msg)
        }
    })?;
    Ok(path.map(|path| DeckPath { path, order }))
}

#[pymethods]
impl DeckPath {
    /// The points on the grid, then one 12 m out from either end.
    fn queries<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyArray2<f64>>> {
        matrix(py, &self.path.query)
    }

    /// `ground`: the heights at the points of `queries`. `crossings`: (part,
    /// arc, height, clearance, whether a road's).
    #[allow(clippy::too_many_arguments)]
    fn constrain<'py>(
        &self,
        py: Python<'py>,
        ground: &Bound<'py, PyAny>,
        ends: Ends,
        crossings: Vec<(i64, f64, f64, f64, bool)>,
        spans: Vec<(i64, f64, f64, f64)>,
        lift: f64,
        cfg: Config,
    ) -> PyResult<Bounds<'py>> {
        let (approach, reach, junction, grade, half, corridor) = cfg;
        if !(approach >= 0.) || half < 0. || corridor < 0. {
            return Err(PyValueError::new_err("invalid deck path settings"));
        }
        let rules = Rules {
            approach,
            reach,
            junction,
            grade,
            half,
            corridor,
        };
        let samples = heights(ground)?;
        let g = samples.as_slice()?;
        if g.len() != self.path.query.len() {
            return Err(PyValueError::new_err("expected one ground height a deck path point"));
        }
        let c = py.detach(|| self.path.constrain(g, ends, lift, &crossings, &spans, &rules));
        Ok((
            PyArray1::from_slice(py, &self.path.stations),
            c.required.into_pyarray(py),
            c.cap.into_pyarray(py),
            c.start,
            c.end,
        ))
    }

    /// The crest radius of the path's longest part.
    fn crest(&self, crest: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
        radius(crest, self.path.crest())
    }

    /// Each part's heights from the path's (z at its stations).
    fn project<'py>(&self, py: Python<'py>, z: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
        let z = heights(z)?;
        let z = z.as_slice()?;
        if z.len() != self.path.stations.len() {
            return Err(PyValueError::new_err("fp and xp are not of the same length."));
        }
        let out = PyDict::new(py);
        for &(k, _) in &self.order {
            out.set_item(k, self.path.project(k, z).into_pyarray(py))?;
        }
        Ok(out)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_PATH_ABI", 2)?;
    m.add_function(wrap_pyfunction!(deck_simple_path, m)?)?;
    m.add_class::<DeckPath>()?;
    m.add_function(wrap_pyfunction!(deck_path, m)?)?;
    m.add_function(wrap_pyfunction!(deck_path_crest, m)?)?;
    m.add_function(wrap_pyfunction!(deck_path_direction, m)?)?;
    Ok(())
}
