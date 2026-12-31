//! Temporary text boundary for traffic pose and suspension values.
use earth_launcher::offsets::{self, Error};
use pyo3::{exceptions::PyValueError, prelude::*, pybacked::PyBackedStr, types::PyString};

fn error(py: Python<'_>, e: Error) -> PyErr {
    match e {
        Error::MissingAxle => PyValueError::new_err("missing axle offset"),
        Error::Number(raw) => match PyString::new(py, &raw).repr() {
            Ok(literal) => {
                PyValueError::new_err(format!("could not convert string to float: {literal}"))
            }
            Err(err) => err,
        },
    }
}

#[pyfunction]
fn traffic_vector(py: Python<'_>, row: &str, key: &str, default: f64) -> PyResult<Vec<f64>> {
    py.detach(|| offsets::vector(row, key, default))
        .map(Vec::from)
        .map_err(|e| error(py, e))
}

type Hub = (char, (f64, f64, f64));
#[pyfunction]
fn traffic_stock_hubs(py: Python<'_>, section: &str) -> PyResult<Vec<Hub>> {
    let hubs = py
        .detach(|| offsets::stock(section))
        .map_err(|e| error(py, e))?;
    Ok(hubs
        .into_iter()
        .map(|(a, [x, y, z])| (a, (x, y, z)))
        .collect())
}

#[pyfunction]
fn traffic_agent_hubs(
    py: Python<'_>,
    parts: Vec<PyBackedStr>,
    model: &str,
) -> PyResult<Vec<(char, Vec<f64>)>> {
    let sections: Vec<_> = parts.iter().map(|s| &**s).collect();
    let [front, rear] = py
        .detach(|| offsets::agent(&sections, model))
        .map_err(|e| error(py, e))?;
    Ok(vec![('F', front.to_vec()), ('R', rear.to_vec())])
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TRAFFIC_OFFSETS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(traffic_vector, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_stock_hubs, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_agent_hubs, m)?)
}
