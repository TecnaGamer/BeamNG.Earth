//! Temporary Python boundary for the session clock and verified index rows.
use crate::snow_session as session;
use pyo3::{exceptions::PyOverflowError, prelude::*, types::PyInt};

#[pyclass(frozen, module = "earthfast")]
struct SnowSession;

#[pymethods]
impl SnowSession {
    #[staticmethod]
    fn namespace(source: &[u8]) -> (String, String) {
        session::namespace(source)
    }

    #[staticmethod]
    fn filename(name: &str, digest: &str, suffix: &str) -> String {
        session::filename(name, digest, suffix)
    }

    #[staticmethod]
    fn tick<'py>(
        last: &Bound<'py, PyAny>,
        now: &Bound<'py, PyAny>,
        limit: f64,
    ) -> PyResult<Bound<'py, PyAny>> {
        let back = last.sub(now)?.extract()?;
        Ok(if session::hold_clock(back, limit) {
            last
        } else {
            now
        }
        .clone())
    }

    #[staticmethod]
    fn hour(now: &Bound<'_, PyAny>, start: i64, hours: i64, hold: i64) -> PyResult<Option<i64>> {
        // Preserve Python's floor division at hour boundaries, including negative times.
        let quotient = now.floor_div(3600)?;
        let utc = now.py().get_type::<PyInt>().call1((quotient,))?;
        match utc.extract() {
            Ok(t) => Ok(session::hour(t, start, hours, hold)),
            Err(e) if e.is_instance_of::<PyOverflowError>(now.py()) => Ok(None),
            Err(e) => Err(e),
        }
    }

    #[staticmethod]
    fn candidates(entries: &Bound<'_, PyAny>, utc: i64, hold: i64) -> PyResult<Vec<usize>> {
        let mut windows = Vec::with_capacity(entries.len()?);
        for entry in entries.try_iter()? {
            let row = entry?;
            windows.push((row.get_item(1)?.extract()?, row.get_item(2)?.extract()?));
        }
        Ok(session::candidates(&windows, utc, hold))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SNOW_SESSION_ABI", 1)?;
    m.add_class::<SnowSession>()
}
