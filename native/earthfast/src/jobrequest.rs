//! Temporary BNJ1 adapter. Only decoded values and the worker's anchor map
//! cross this boundary. The caller owns all I/O and dispatches the job.
#[path = "../../world-server/src/job_request.rs"]
mod request;

use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString},
};
use request::{Build, Refusal, Survey, Value};

fn numeric(v: &Bound<'_, PyAny>) -> Option<f64> {
    if v.is_exact_instance_of::<PyInt>() || v.is_exact_instance_of::<PyFloat>() {
        v.extract().ok()
    } else {
        None
    }
}

fn value(v: &Bound<'_, PyAny>) -> Value {
    if v.is_exact_instance_of::<PyInt>() {
        if let Ok(i) = v.extract() {
            return Value::Whole(i);
        }
    }
    if let Some(n) = numeric(v) {
        return Value::Number(n);
    }
    if v.is_exact_instance_of::<PyString>() {
        return v.extract().map_or(Value::Invalid, Value::Text);
    }
    if v.is_exact_instance_of::<PyBool>() {
        return v.extract().map_or(Value::Invalid, Value::Flag);
    }
    if let Ok(pair) = v.cast_exact::<PyList>() {
        if pair.len() == 2 {
            let at = |i| pair.get_item(i).ok().and_then(|x| numeric(&x));
            if let (Some(x), Some(y)) = (at(0), at(1)) {
                return Value::Pair(x, y);
            }
        }
    }
    Value::Invalid
}

fn fields<const N: usize>(args: &Bound<'_, PyDict>, keys: [&str; N]) -> PyResult<[Value; N]> {
    let mut values = std::array::from_fn(|_| Value::Invalid);
    for (out, k) in values.iter_mut().zip(keys) {
        if let Some(item) = args.get_item(k)? {
            *out = value(&item);
        }
    }
    Ok(values)
}

// Leave repr of invalid values and Python-specific number formatting to the host.
fn refusal(err: Refusal) -> PyErr {
    match err {
        Refusal::Field(key) => PyValueError::new_err(("field", key)),
        Refusal::Size(size) => PyValueError::new_err(("size", size)),
        Refusal::Step(q) => PyValueError::new_err(("q", q)),
        Refusal::Names => PyValueError::new_err(("names", "")),
        Refusal::Place(aid) => PyValueError::new_err(("aid", aid)),
    }
}

#[pyfunction]
fn job_survey(args: &Bound<'_, PyDict>, sizes: Vec<i64>) -> PyResult<(f64, f64, i64)> {
    let s = Survey::parse(fields(args, request::SURVEY)?, &sizes).map_err(refusal)?;
    Ok((s.lat, s.lon, s.size))
}

type BlockArgs = (
    i64,
    f64,
    f64,
    i64,
    f64,
    f64,
    f64,
    i64,
    String,
    String,
    bool,
    (f64, f64),
);

#[pyfunction]
fn job_build(
    args: &Bound<'_, PyDict>,
    sizes: Vec<i64>,
    steps: Vec<f64>,
    places: &Bound<'_, PyDict>,
) -> PyResult<BlockArgs> {
    let b = Build::parse(fields(args, request::BUILD)?, &sizes, &steps).map_err(refusal)?;
    let previous = places.get_item(b.aid)?.map(|p| p.extract()).transpose()?;
    let place = b.check_place(previous).map_err(refusal)?;
    // A valid request reserves the ID even if the later terrain build fails.
    if previous.is_none() {
        places.set_item(b.aid, place)?;
    }
    Ok((
        b.aid,
        b.survey.lat,
        b.survey.lon,
        b.hm_zoom,
        b.q,
        b.cx,
        b.cy,
        b.survey.size,
        b.name,
        b.ter_name,
        b.provisional,
        b.ground_at,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("JOB_REQUEST_ABI", 1)?;
    m.add("JOB_SURVEY_KEYS", request::SURVEY)?;
    m.add("JOB_BUILD_KEYS", request::BUILD)?;
    m.add_function(wrap_pyfunction!(job_survey, m)?)?;
    m.add_function(wrap_pyfunction!(job_build, m)?)?;
    Ok(())
}
