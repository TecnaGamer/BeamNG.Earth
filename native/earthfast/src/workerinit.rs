//! Typed worker startup boundary. No environment, filesystem or process access.
#[path = "../../world-server/src/worker_init.rs"]
mod core;

use self::core::{Edit, Inherited, Startup, Value};
use pyo3::{
    prelude::*,
    types::{PyBool, PyInt, PyString},
};

fn value(obj: &Bound<'_, PyAny>) -> Value {
    if obj.is_none() {
        Value::Null
    } else if obj.is_exact_instance_of::<PyBool>() {
        Value::Flag
    } else if obj.is_exact_instance_of::<PyInt>() {
        obj.extract().map_or(Value::Invalid, Value::Whole)
    } else if obj.is_exact_instance_of::<PyString>() {
        obj.extract().map_or(Value::Invalid, Value::Text)
    } else {
        Value::Invalid
    }
}

#[pyfunction]
fn worker_header(fields: [Bound<'_, PyAny>; 18], absolute: [bool; 3]) -> Option<&'static str> {
    core::invalid_header(fields.each_ref().map(value), absolute)
}

#[pyfunction]
fn worker_run(fields: Vec<(String, Bound<'_, PyAny>)>, pages_absolute: bool) -> Option<String> {
    fields
        .into_iter()
        .find_map(|(name, v)| (!core::run_value(&name, value(&v), pages_absolute)).then_some(name))
}

#[pyfunction]
fn worker_session(parent_matches: bool, name: &str) -> bool {
    core::session(parent_matches, name)
}

#[pyfunction]
fn worker_refusal(
    offline: bool,
    roads: bool,
    grading: bool,
    widths: bool,
    gas: bool,
    pages: Option<(bool, bool, bool)>,
) -> Option<&'static str> {
    core::refusal(offline, roads, grading, widths, gas, pages)
}

type Settings = (u32, String, u32, String, String);
type EnvironmentEdit = (&'static str, String, Option<String>);

#[pyfunction]
fn worker_environment(
    settings: Settings,
    run: Vec<(String, Option<String>)>,
    inherited: (bool, bool, bool, bool),
) -> Vec<EnvironmentEdit> {
    let (host_pid, user, cache_mb, bridge, netgate) = settings;
    let (linux, net_shared, stage_share, first_fanout) = inherited;
    core::environment(
        Startup {
            host_pid,
            user,
            cache_mb,
            bridge,
            netgate,
            run,
        },
        Inherited {
            linux,
            net_shared,
            stage_share,
            first_fanout,
        },
    )
    .into_iter()
    .map(|edit| match edit {
        Edit::Default(k, v) => ("default", k.into(), Some(v.into())),
        Edit::Set(k, v) => ("set", k, Some(v)),
        Edit::Remove(k) => ("remove", k, None),
    })
    .collect()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WORKER_INIT_ABI", 1)?;
    m.add("WORKER_INIT_KEYS", core::INIT)?;
    m.add_function(wrap_pyfunction!(worker_header, m)?)?;
    m.add_function(wrap_pyfunction!(worker_run, m)?)?;
    m.add_function(wrap_pyfunction!(worker_session, m)?)?;
    m.add_function(wrap_pyfunction!(worker_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(worker_environment, m)?)?;
    Ok(())
}
