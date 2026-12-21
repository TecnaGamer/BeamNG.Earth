//! Bridge path adapters. The graph, ground sampling and vertical profile callbacks
//! remain shared with the branching deck solver.
mod core;
use self::core::{Ends, Path, Point, Rules};
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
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

type Config = (f64, f64, f64, f64, f64, f64, f64);
type Output<'py> = (
    Bound<'py, PyDict>,
    Bound<'py, PyArray2<f64>>,
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyAny>,
);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn deck_path_curve<'py>(
    py: Python<'py>,
    lines: &Bound<'py, PyAny>,
    order: Vec<(i64, bool)>,
    ground_fn: &Bound<'py, PyAny>,
    crossings: &Bound<'py, PyAny>,
    spans: &Bound<'py, PyAny>,
    clear: f64,
    lift: f64,
    max_grade: &Bound<'py, PyAny>,
    crest: &Bound<'py, PyAny>,
    ends: Ends,
    profile: &Bound<'py, PyAny>,
    road_clear: &Bound<'py, PyAny>,
    cfg: Config,
) -> PyResult<Option<Output<'py>>> {
    let (step, approach, reach, junction, grade, half, corridor) = cfg;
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
    let mut input = Vec::with_capacity(order.len());
    for &(k, r) in &order {
        input.push((k, r, points(&lines.get_item(k)?)?));
    }
    let Some(mut path) = py.detach(|| Path::make(input, step)).map_err(|msg| {
        if msg == "cannot convert float infinity to integer" {
            PyOverflowError::new_err(msg)
        } else {
            PyValueError::new_err(msg)
        }
    })?
    else {
        return Ok(None);
    };
    let n = path.stations.len();
    let raw = ground_fn.call1((matrix(py, &path.query)?,))?;
    let ground = py.import("numpy")?.call_method1("asarray", (raw, "float64"))?;
    let samples = heights(&ground)?;
    let g = samples.as_slice()?;
    if g.is_empty() {
        return Err(PyIndexError::new_err("index 0 is out of bounds for axis 0 with size 0"));
    }
    for (i, end) in [ends.0, ends.1].iter().enumerate() {
        let outside = g.len().saturating_sub(n);
        if end.is_none() && outside <= i {
            return Err(PyIndexError::new_err(format!(
                "index {i} is out of bounds for axis 0 with size {outside}"
            )));
        }
    }
    if g.len() < n {
        return Err(PyValueError::new_err("fp and xp are not of the same length."));
    }
    let mut roads = Vec::new();
    for crossing in crossings.try_iter()? {
        let cr = crossing?;
        let extra = if cr.len()? > 3 {
            cr.get_item(3)?
        } else {
            py.None().into_bound(py)
        };
        // A signed RoadClear is a float, but still gets the wider road corridor.
        let road = extra.is_none() || extra.is_instance(road_clear)?;
        let clearance = if extra.is_none() { clear } else { extra.extract()? };
        roads.push((
            cr.get_item(0)?.extract()?,
            cr.get_item(1)?.extract()?,
            cr.get_item(2)?.extract()?,
            clearance,
            road,
        ));
    }
    let spans = spans.try_iter()?.map(|v| v?.extract()).collect::<PyResult<Vec<_>>>()?;
    let c = py.detach(|| path.constrain(g, ends, lift, &roads, &spans, &rules));
    drop(samples);
    let s = PyArray1::from_slice(py, &path.stations);
    let kw = PyDict::new(py);
    // Transfer the two full-grid buffers to NumPy instead of keeping
    // duplicate vectors alive for the duration of the profile callback.
    kw.set_item("cap", c.cap.into_pyarray(py))?;
    kw.set_item("crest_r", radius(crest, path.crest())?)?;
    let grid = ground.get_item(py.import("builtins")?.getattr("slice")?.call1((n,))?)?;
    let z = profile.call(
        (
            &s,
            grid,
            c.required.into_pyarray(py),
            c.start.0,
            c.end.0,
            c.start.1,
            c.end.1,
            max_grade,
            lift,
        ),
        Some(&kw),
    )?;
    drop(kw);
    drop(ground);
    let result = heights(&z)?;
    let y = result.as_slice()?;
    if y.len() != n {
        return Err(PyValueError::new_err("fp and xp are not of the same length."));
    }
    let out = PyDict::new(py);
    for (k, _) in order {
        out.set_item(k, PyArray1::from_slice(py, &path.project(k, y)))?;
    }
    path.query.truncate(n);
    let xy = numpy::ndarray::Array2::from_shape_vec((n, 2), path.query.into_flattened()).expect("two coordinates");
    Ok(Some((out, xy.into_pyarray(py), s, z)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_PATH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(deck_simple_path, m)?)?;
    m.add_function(wrap_pyfunction!(deck_path_curve, m)?)?;
    m.add_function(wrap_pyfunction!(deck_path_crest, m)?)?;
    m.add_function(wrap_pyfunction!(deck_path_direction, m)?)?;
    Ok(())
}
