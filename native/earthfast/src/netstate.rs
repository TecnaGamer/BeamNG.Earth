//! Bridge to the existing shared-memory owner. Do not retain a reference to
//! its buffer or release the GIL while accessing Python objects.
mod progress;

use progress::{Activity, Meter};
use pyo3::{prelude::*, types::PyBytes};

#[pyclass]
#[derive(Default)]
struct NetActivity(Activity);

#[pymethods]
impl NetActivity {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn begin(&mut self, host: Option<&str>) {
        self.0.begin(host);
    }

    fn end(&mut self, bytes: i128, host: Option<&str>) {
        self.0.end(bytes, host);
    }

    fn wait(&mut self, host: &str, on: bool) {
        self.0.wait(host, on);
    }

    fn top(&self) -> Option<(&str, i64)> {
        self.0.top()
    }

    fn record<'py>(
        &self,
        py: Python<'py>,
        pid: i64,
        now: f64,
        index: i32,
        count: i64,
    ) -> Bound<'py, PyBytes> {
        PyBytes::new(py, &self.0.record(pid, now, index, count))
    }
}

#[pyclass]
#[derive(Default)]
struct NetMeter(Meter);

#[pymethods]
impl NetMeter {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn read(&mut self, now: f64, active: i128, bytes: i128) -> (i128, f64, f64) {
        self.0.read(now, active, bytes)
    }
}

#[pyfunction]
fn net_claim<'py>(
    py: Python<'py>,
    block: &[u8],
    pid: i64,
    now: f64,
) -> Option<(usize, Option<Bound<'py, PyBytes>>)> {
    let (slot, fresh) = progress::claim(block, pid, now)?;
    let row = if fresh {
        Some(PyBytes::new(
            py,
            &Activity::default().record(pid, now, -1, 0),
        ))
    } else {
        None
    };
    Some((slot, row))
}

#[pyfunction]
fn net_snapshot(block: &[u8], detail: bool) -> (i128, i128, Option<i32>, i64) {
    progress::snapshot(block, detail)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("NET_STATE_ABI", 1)?;
    m.add("NET_STATE_SLOTS", progress::SLOTS)?;
    m.add("NET_STATE_SIZE", progress::SIZE)?;
    m.add_class::<NetActivity>()?;
    m.add_class::<NetMeter>()?;
    m.add_function(wrap_pyfunction!(net_claim, m)?)?;
    m.add_function(wrap_pyfunction!(net_snapshot, m)?)?;
    Ok(())
}
