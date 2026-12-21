//! HostStream's event-loop state. Frames move by reference from Host.take
//! into the queue. Only the asyncio futures stay with the loop adapter.
mod core;
use self::core::{Inbox, Read, Stats};
use pyo3::class::gc::{PyTraverseError, PyVisit};
use pyo3::exceptions::{PyConnectionResetError, PyOSError, PyRuntimeError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Obj<'py> = Bound<'py, PyAny>;

#[pyclass(module = "earthfast")]
struct HostStreamState {
    inbox: Inbox<Py<PyAny>, Py<PyAny>>,
}

#[pymethods]
impl HostStreamState {
    #[new]
    fn new() -> Self {
        Self {
            inbox: Inbox::new(),
        }
    }

    // Exceptions can refer to this object through their Python tracebacks.
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for v in &self.inbox.frames {
            visit.call(v)?;
        }
        visit.call(&self.inbox.protocol_error)?;
        visit.call(&self.inbox.socket_error)
    }
    fn __clear__(&mut self) {
        self.inbox = Inbox::new();
    }

    fn frame(&mut self, data: Py<PyAny>) {
        self.inbox.frames.push_back(data);
    }

    fn frames(&self, py: Python<'_>) -> Vec<Py<PyAny>> {
        self.inbox.frames.iter().map(|v| v.clone_ref(py)).collect()
    }

    fn finish(&mut self, end: &Obj<'_>, protocol_error: &Obj<'_>) -> PyResult<()> {
        let py = end.py();
        let failure = if end.is_none() {
            None
        } else {
            let code = end.get_item(0)?;
            let text = end.get_item(1)?;
            let protocol = end.get_item(2)?.is_truthy()?;
            let error = if protocol {
                protocol_error.call1((text,))?
            } else if code.is_none() {
                py.get_type::<PyConnectionResetError>().call1((text,))?
            } else {
                py.get_type::<PyOSError>().call1((code, text))?
            };
            Some((error.unbind(), protocol))
        };
        self.inbox.finish(failure);
        Ok(())
    }

    /// Report consumed bytes to the wire before decoding, including the
    /// four-byte frame header. Even malformed JSON frees reader credit.
    fn read(&mut self, wire: &Obj<'_>, waiting: bool) -> PyResult<Py<PyAny>> {
        let py = wire.py();
        match self.inbox.read(waiting) {
            Read::Frame(data) => {
                wire.call_method1("consumed", (data.bind(py).len()? + 4,))?;
                Ok(data)
            }
            Read::Failed(e) => Err(PyErr::from_value(e.bind(py).clone())),
            Read::Eof => Ok(py.None()),
            Read::Wait => Ok(py.NotImplemented()),
            Read::Concurrent => Err(PyRuntimeError::new_err(
                "next_message() called while another coroutine is already waiting for a message",
            )),
        }
    }

    fn start_drain(&self, wire: &Obj<'_>) -> PyResult<bool> {
        if let Some(e) = &self.inbox.socket_error {
            return Err(PyErr::from_value(e.bind(wire.py()).clone()));
        }
        wire.call_method0("is_closing")?.is_truthy()
    }

    fn drain_wait(&self, wire: &Obj<'_>, first: bool) -> PyResult<bool> {
        // Once waiting, both a drained queue and a lost connection finish
        // the wait without an exception, as with asyncio.StreamWriter.
        if first && wire.call_method0("lost")?.is_truthy()? {
            return Err(PyConnectionResetError::new_err("Connection lost"));
        }
        wire.call_method0("drain_wait")?.is_truthy()
    }

    fn closed(&self, wire: &Obj<'_>) -> PyResult<bool> {
        Ok(self.inbox.ended && wire.call_method0("lost")?.is_truthy()?)
    }
}

/// Apply one batch in wire order. A connection can be accepted and
/// immediately receive data in this batch, or already have been removed.
#[pyfunction]
fn host_dispatch(server: &Obj<'_>, batch: &Bound<'_, PyList>) -> PyResult<()> {
    if batch.is_empty() {
        return Ok(());
    }
    server.setattr("batches", server.getattr("batches")?.extract::<u64>()? + 1)?;
    let streams = server.getattr("_streams")?.cast_into::<PyDict>()?;
    // The first frame wakes the loop's waiting future. Consecutive
    // frames for that same stream cannot wake it twice before we return.
    let mut previous: Option<(u64, Bound<'_, HostStreamState>)> = None;
    for (index, item) in batch.iter().enumerate() {
        let item = item.cast::<PyTuple>()?;
        let cid = item.get_item(0)?.extract::<u64>()?;
        let kind = item.get_item(1)?.extract::<u8>()?;
        if let Some((last, state)) = &previous {
            if kind == 1 && *last == cid {
                state.try_borrow_mut()?.frame(item.get_item(2)?.unbind());
                continue;
            }
        }
        previous = None;
        if kind == 0 {
            server.call_method1("_accept", (cid, item.get_item(2)?))?;
            continue;
        }
        let Some(stream) = streams.get_item(cid)?.filter(|v| !v.is_none()) else {
            continue;
        };
        match kind {
            1 => {
                stream.call_method1("_feed_frame", (item.get_item(2)?,))?;
                if index + 1 < batch.len() {
                    previous = stream
                        .getattr("_state")
                        .ok()
                        .and_then(|state| state.cast_into::<HostStreamState>().ok())
                        .map(|state| (cid, state));
                }
            }
            2 => {
                stream.call_method1("_feed_end", (item.get_item(2)?,))?;
            }
            _ => {
                stream.call_method0("_wake_drain")?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
fn host_summary(stats: &Bound<'_, PyDict>) -> PyResult<Option<String>> {
    let st = stats.as_any();
    let frames_in = st.get_item("frames_in")?.extract()?;
    let frames_out = st.get_item("frames_out")?.extract()?;
    if frames_in == 0 && frames_out == 0 {
        return Ok(None);
    }
    Ok(Some(
        Stats {
            frames_in,
            frames_out,
            bytes_in: st.get_item("bytes_in")?.extract()?,
            bytes_out: st.get_item("bytes_out")?.extract()?,
            p50: st.get_item("wait_p50_ms")?.extract()?,
            p99: st.get_item("wait_p99_ms")?.extract()?,
            max: st.get_item("wait_max_ms")?.extract()?,
            merged: stats
                .get_item("merged")?
                .map(|v| v.extract())
                .transpose()?
                .unwrap_or_default(),
        }
        .summary(),
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("HOST_STREAM_ABI", 1)?;
    m.add_class::<HostStreamState>()?;
    m.add_function(wrap_pyfunction!(host_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(host_summary, m)?)
}
