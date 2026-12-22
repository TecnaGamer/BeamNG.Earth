//! Python owns the live connections and performs the two blocking collector
//! calls. Check the buffer and mode after those calls, just before each send.
mod core;
use self::core::{Mode, Subscription};
use pyo3::{
    exceptions::{PyAttributeError, PyValueError},
    prelude::*,
    types::{PyBool, PyDict, PyInt, PyList},
};

#[pyfunction]
fn profiler_request(
    conn: &Bound<'_, PyAny>,
    msg: &Bound<'_, PyDict>,
    clock: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = conn.py();
    let raw = msg.get_item("mode")?;
    let mode = raw.as_ref().map(|v| v.extract::<&str>().unwrap_or(""));
    let enabled = msg
        .get_item("enabled")?
        .is_some_and(|v| v.is(&PyBool::new(py, true)));
    let probe = msg
        .get_item("probe")?
        .filter(|v| v.is_exact_instance_of::<PyInt>())
        .and_then(|v| v.extract::<i32>().ok());
    let s = Subscription::parse(mode, enabled, probe).map_err(PyValueError::new_err)?;
    conn.setattr("profile_mode", s.mode.name())?;
    if s.enabled {
        conn.setattr("profile_until", s.deadline(clock.call0()?.extract()?))?;
    } else {
        conn.setattr("profile_until", 0)?;
    }
    if let Some(probe) = s.pong {
        let pong = PyDict::new(py);
        pong.set_item("type", "runtime_profiler_pong")?;
        pong.set_item("probe", probe)?;
        conn.call_method1("send", (pong,))?;
    }
    Ok(())
}

fn client_mode(c: &Bound<'_, PyAny>) -> PyResult<Mode> {
    match c.getattr("profile_mode") {
        Ok(m) if m.eq("essential")? => Ok(Mode::Essential),
        Ok(_) => Ok(Mode::Full),
        Err(e) if e.is_instance_of::<PyAttributeError>(c.py()) => Ok(Mode::Full),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn profiler_clients<'py>(
    connections: &Bound<'py, PyAny>,
    clock: &Bound<'py, PyAny>,
    publish: f64,
) -> PyResult<(Bound<'py, PyList>, &'static str, f64)> {
    let clients = PyList::empty(connections.py());
    for c in connections.try_iter()? {
        let c = c?;
        let end = match c.getattr("profile_until") {
            Ok(v) => v.extract::<f64>()?,
            Err(e) if e.is_instance_of::<PyAttributeError>(c.py()) => 0.,
            Err(e) => return Err(e),
        };
        if end > clock.call0()?.extract()? {
            clients.append(c)?;
        }
    }
    let mut mode = Mode::Essential;
    for c in clients.iter() {
        if client_mode(&c)? == Mode::Full {
            mode = Mode::Full;
            break;
        }
    }
    Ok((clients, mode.name(), mode.interval(publish)))
}

fn essential(profile: &Bound<'_, PyDict>) -> PyResult<()> {
    let py = profile.py();
    profile.set_item("active", PyList::empty(py))?;
    profile.set_item("recent", PyList::empty(py))?;
    let io = profile
        .get_item("io")?
        .ok_or_else(|| PyValueError::new_err("missing profiler IO snapshot"))?
        .cast_into::<PyDict>()?
        .copy()?;
    io.set_item("mode", "essential")?;
    io.set_item("processes", PyList::empty(py))?;
    let services = PyList::empty(py);
    if let Some(rows) = io.get_item("services")? {
        for row in rows.try_iter()? {
            let clean = row?.cast_into::<PyDict>()?.copy()?;
            for key in ["responseHistory", "responseP95Ms", "jitterMs"] {
                if clean.contains(key)? {
                    clean.del_item(key)?;
                }
            }
            services.append(clean)?;
        }
    }
    io.set_item("services", services)?;
    profile.set_item("io", io)
}

#[pyfunction]
fn profiler_send(
    clients: &Bound<'_, PyList>,
    state: &Bound<'_, PyDict>,
    mode: &str,
) -> PyResult<()> {
    for c in clients.iter() {
        let size = c
            .getattr("writer")?
            .getattr("transport")?
            .call_method0("get_write_buffer_size")?
            .extract()?;
        if !core::writable(size) {
            continue;
        }
        let client = client_mode(&c)?;
        let profile = state.copy()?;
        profile.set_item("collectionMode", mode)?;
        profile.set_item("mode", client.name())?;
        if client == Mode::Essential {
            essential(&profile)?;
        }
        let reply = PyDict::new(c.py());
        reply.set_item("type", "runtime_profiler")?;
        reply.set_item("profile", profile)?;
        c.call_method1("send", (reply,))?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROFILER_STREAM_ABI", 1)?;
    m.add_function(wrap_pyfunction!(profiler_request, m)?)?;
    m.add_function(wrap_pyfunction!(profiler_clients, m)?)?;
    m.add_function(wrap_pyfunction!(profiler_send, m)?)?;
    Ok(())
}
