//! Preserve the reporter's Python dictionary objects and callback boundaries.
//! Only the transport adapter knows about the REJECTED identity sentinel.
mod policy;

use policy::{Answer, Attempt, Batch, Consent};
use pyo3::{
    prelude::*,
    types::{PyBool, PyDict, PyStringMethods},
};

#[pyfunction]
fn report_choices<'py>(
    py: Python<'py>,
    current: bool,
    settings: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let enabled = |name: &str| -> PyResult<bool> {
        Ok(!settings
            .call_method1("get", (name, true))?
            .is(&PyBool::new(py, false)))
    };
    let choice = if current && enabled("telemetry")? {
        Consent::new(true, enabled("telemetryNet")?, enabled("telemetryPerf")?)
    } else {
        Consent::default()
    };
    let out = PyDict::new(py);
    out.set_item("main", choice.main)?;
    out.set_item("net", choice.network)?;
    out.set_item("perf", choice.performance)?;
    Ok(out)
}

#[pyfunction]
fn report_upload(mode: &Bound<'_, PyAny>, version: &Bound<'_, PyAny>) -> PyResult<bool> {
    let always = mode.is(&PyBool::new(mode.py(), true));
    // With uploads enabled in every build, even an unprintable version is
    // irrelevant. Matching only ASCII markers also works on surrogate escapes.
    let text = if always || !version.is_truthy()? {
        None
    } else {
        Some(version.str()?)
    };
    let value = text
        .as_ref()
        .map(|v| v.to_string_lossy())
        .unwrap_or_default();
    Ok(policy::upload_enabled(
        always,
        !always && mode.eq("dev")?,
        &value,
    ))
}

type Counts<'py> = (Bound<'py, PyDict>, Bound<'py, PyDict>);
type Report<'py> = (u64, Bound<'py, PyDict>, Bound<'py, PyDict>);

#[pyfunction]
fn report_begin<'py>(
    reporter: &Bound<'py, PyAny>,
    allowed: &Bound<'py, PyDict>,
    sources: Bound<'py, PyDict>,
    detail: Bound<'py, PyDict>,
) -> PyResult<Option<Report<'py>>> {
    let py = reporter.py();
    let main = allowed.call_method1("get", ("main",))?.is_truthy()?;
    let network = main && allowed.call_method1("get", ("net",))?.is_truthy()?;
    let sequence = reporter.getattr("seq")?.extract()?;
    let pending = reporter
        .getattr("pending")?
        .extract::<Option<Report>>()?
        .map(|(sequence, s, d)| Batch {
            sequence,
            counts: (s, d),
        });
    let empty = || -> Counts { (PyDict::new(py), PyDict::new(py)) };
    let (send, carry) =
        match policy::begin(main, network, sequence, pending, (sources, detail), empty) {
            Attempt::Skip => {
                reporter.setattr("carry", PyDict::new(py))?;
                reporter.setattr("pending", py.None())?;
                return Ok(None);
            }
            Attempt::Fresh(batch) => {
                reporter.setattr("pending", py.None())?;
                reporter.setattr("seq", batch.sequence)?;
                (batch, empty())
            }
            Attempt::Retry { original, carry } => (original, carry),
        };
    reporter.setattr("carry", carry.0)?;
    reporter.setattr("carry_dem", carry.1)?;
    let (sources, detail) = send.counts;
    Ok(Some((send.sequence, sources, detail)))
}

#[pyfunction]
fn report_pending<'py>(
    sent: Bound<'py, PyAny>,
    got: &Bound<'py, PyAny>,
    rejected: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let answer = if got.is(rejected) {
        Answer::Rejected
    } else if got.is_truthy()? {
        Answer::Accepted
    } else {
        Answer::Unknown
    };
    Ok(answer.pending(sent))
}

#[pyfunction]
fn report_http<'py>(
    py: Python<'py>,
    status: i64,
    error: bool,
    rejected: Bound<'py, PyAny>,
) -> Bound<'py, PyAny> {
    match Answer::http(status, error) {
        Answer::Rejected => rejected,
        answer => PyBool::new(py, answer == Answer::Accepted)
            .to_owned()
            .into_any(),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("REPORT_POLICY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(report_choices, m)?)?;
    m.add_function(wrap_pyfunction!(report_upload, m)?)?;
    m.add_function(wrap_pyfunction!(report_begin, m)?)?;
    m.add_function(wrap_pyfunction!(report_pending, m)?)?;
    m.add_function(wrap_pyfunction!(report_http, m)?)?;
    Ok(())
}
