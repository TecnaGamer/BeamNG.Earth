//! Read-only position feed for local companion applications.
mod core;
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn feed_init<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    app_version: &Obj<'py>,
    origins: &Obj<'py>,
    mode: &Obj<'py>,
    clock: &Obj<'py>,
) -> PyResult<()> {
    let py = ctx.py();
    if app_version.is_truthy()? {
        m.setattr(intern!(py, "app_version"), app_version)?;
    } else {
        m.setattr(intern!(py, "app_version"), "")?;
    }
    m.setattr(
        intern!(py, "origins"),
        py.get_type::<PySet>().call1((origins,))?,
    )?;
    m.setattr(intern!(py, "mode"), mode)?;
    m.setattr(intern!(py, "clock"), clock)?;
    m.setattr(intern!(py, "pose"), py.None())?;
    m.setattr(intern!(py, "port"), py.None())?;
    m.setattr(intern!(py, "_streams"), PySet::empty(py)?)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn feed_publish<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    speed: &Obj<'py>,
    vx: &Obj<'py>,
    vy: &Obj<'py>,
    anchor_id: &Obj<'py>,
) -> PyResult<()> {
    let py = ctx.py();
    // float() also accepts text and bytes. Only malformed coordinates
    // are ignored; velocity and clock errors must reach the caller.
    let float = py.get_type::<PyFloat>();
    let convert = |v: &Obj<'py>| {
        if v.is_exact_instance_of::<PyFloat>() {
            Ok(v.clone())
        } else {
            float.call1((v,))
        }
    };
    let coords = || -> PyResult<_> { Ok((convert(lat)?, convert(lon)?)) };
    let (lat, lon) = match coords() {
        Err(err)
            if err.is_instance_of::<PyTypeError>(py) || err.is_instance_of::<PyValueError>(py) =>
        {
            return Ok(())
        }
        pair => pair?,
    };
    if !core::pose_valid(lat.extract()?, lon.extract()?) {
        return Ok(());
    }
    let number = |v: &Obj<'py>| -> PyResult<Obj<'py>> {
        if v.is_truthy()? {
            convert(v)
        } else {
            Ok(PyFloat::new(py, 0.0).into_any())
        }
    };
    let ve = number(vx)?;
    let vn = number(vy)?;
    let bearing = core::pose_bearing(ve.extract()?, vn.extract()?);
    let pose = PyDict::new(py);
    pose.set_item(intern!(py, "ok"), true)?;
    pose.set_item(intern!(py, "lat"), lat)?;
    pose.set_item(intern!(py, "lon"), lon)?;
    pose.set_item(intern!(py, "speed"), number(speed)?)?;
    pose.set_item(intern!(py, "ve"), ve)?;
    pose.set_item(intern!(py, "vn"), vn)?;
    pose.set_item(intern!(py, "bearing"), bearing)?;
    if anchor_id.is_instance(&py.get_type::<PyInt>())? {
        pose.set_item(intern!(py, "anchorId"), anchor_id)?;
    } else {
        pose.set_item(intern!(py, "anchorId"), py.None())?;
    }
    pose.set_item(intern!(py, "t"), m.call_method0(intern!(py, "clock"))?)?;
    let key = intern!(py, "pose");
    m.setattr(key, pose)?;
    // Snapshot membership once; a callback can remove another stream
    // or publish a newer pose before the next queue is served.
    let streams = m.getattr(intern!(py, "_streams"))?;
    if streams
        .cast_exact::<PySet>()
        .is_ok_and(|set| set.is_empty())
    {
        return Ok(());
    }
    let snapshot = py.get_type::<PyList>().call1((streams,))?;
    for stream in snapshot.try_iter()? {
        let q = stream?;
        if q.call_method0(intern!(py, "qsize"))?
            .lt(core::POSE_QUEUE_LIMIT)?
        {
            q.call_method1(intern!(py, "put_nowait"), (m.getattr(key)?,))?;
        }
    }
    Ok(())
}

#[pyfunction]
fn feed_host_ok<'py>(_ctx: &Obj<'py>, m: &Obj<'py>, host: &Obj<'py>) -> PyResult<bool> {
    if m.getattr("mode")?.eq("lan")? {
        return Ok(true);
    }
    let py = m.py();
    let host = if host.is_truthy()? {
        host.clone()
    } else {
        intern!(py, "").clone().into_any()
    };
    if let Ok(s) = host.cast_exact::<PyString>() {
        let port = m.getattr("port")?;
        if let (Ok(h), Ok(p)) = (s.to_str(), port.cast_exact::<PyInt>()) {
            if let Ok(number) = p.extract::<u16>() {
                return Ok(core::http_local(h, number));
            }
        }
    }
    // Preserve the string protocol for subclasses, lone surrogates and non-socket ports.
    let value = host.call_method0("strip")?.call_method0("lower")?;
    let ip = intern!(py, "127.0.0.1:{}").call_method1("format", (m.getattr("port")?,))?;
    let name = intern!(py, "localhost:{}").call_method1("format", (m.getattr("port")?,))?;
    Ok(ip.eq(&value)? || name.eq(&value)?)
}

#[pyfunction]
fn feed_headers<'py>(
    _ctx: &Obj<'py>,
    m: &Obj<'py>,
    status: &Obj<'py>,
    ctype: &Obj<'py>,
    origin: &Obj<'py>,
    extra: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = m.py();
    fn plain<'a>(s: &'a Obj<'_>) -> Option<&'a str> {
        s.cast_exact::<PyString>().ok()?.to_str().ok()
    }
    let mut head = if let (Some(s), Some(c)) = (plain(status), plain(ctype)) {
        PyString::new(py, &core::http_headers(s, c)).into_any()
    } else {
        PyString::new(py, &core::http_headers("{}", "{}"))
            .call_method1("format", (status, ctype))?
    };
    if origin.is_truthy()? && m.getattr("origins")?.contains(origin)? {
        let cors = if let Some(o) = plain(origin) {
            PyString::new(py, &core::http_cors(o)).into_any()
        } else {
            PyString::new(py, &core::http_cors("{}")).call_method1("format", (origin,))?
        };
        head = head.add(cors)?;
    }
    head.add(extra)
}

type HttpStep<'py> = (Option<&'static str>, Obj<'py>);

fn http_close<'py>(writer: &Obj<'py>) -> PyResult<HttpStep<'py>> {
    writer.call_method0("close")?;
    Ok((None, writer.py().None().into_bound(writer.py())))
}

fn http_read_error<'py>(ctx: &Obj<'py>, writer: &Obj<'py>, err: PyErr) -> PyResult<HttpStep<'py>> {
    let aio = ctx.getattr("asyncio")?;
    for kind in ["TimeoutError", "IncompleteReadError", "LimitOverrunError"] {
        if err.value(ctx.py()).is_instance(&aio.getattr(kind)?)? {
            return http_close(writer);
        }
    }
    if err.is_instance_of::<PyConnectionError>(ctx.py()) {
        return http_close(writer);
    }
    Err(err)
}

fn http_pose<'py>(m: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = m.py();
    if !m.getattr("pose")?.is_truthy()? {
        let empty = PyDict::new(py);
        empty.set_item("ok", false)?;
        return Ok(empty.into_any());
    }
    let builtins = py.import("builtins")?;
    let pose = m.getattr("pose")?;
    let elapsed = m
        .call_method0("clock")?
        .sub(m.getattr("pose")?.get_item("t")?)?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("age", builtins.call_method1("round", (elapsed, 3))?)?;
    builtins.getattr("dict")?.call((pose,), Some(&kwargs))
}

fn http_reply<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    reader: &Obj<'py>,
    writer: &Obj<'py>,
    head: &Obj<'py>,
) -> PyResult<HttpStep<'py>> {
    use core::HttpRoute::*;
    let py = m.py();
    let decoded = head
        .call_method1("decode", ("latin-1",))?
        .extract::<String>()?;
    let request = core::http_request(&decoded);
    let origin = request.origin;
    let route = request.route::<PyErr>(
        |host| m.call_method1("_host_ok", (host,))?.is_truthy(),
        || {
            m.getattr("_streams")?
                .len()?
                .into_pyobject(py)?
                .ge(ctx.getattr("MAX_CLIENTS")?)
        },
    )?;
    // Use the existing encoder for its escaping, float spelling and ordered mappings.
    let (status, body) = match route {
        Reply(status, body) => (status, PyString::new(py, body).into_any()),
        Info => {
            let dumps = ctx.getattr("json")?.getattr("dumps")?;
            let info = PyDict::new(py);
            info.set_item("api", 1)?;
            info.set_item("app", m.getattr("app_version")?)?;
            ("200 OK", dumps.call1((info,))?)
        }
        Pose => {
            let pose = http_pose(m)?;
            (
                "200 OK",
                ctx.getattr("json")?.call_method1("dumps", (pose,))?,
            )
        }
        Stream => {
            return Ok((
                Some("stream"),
                m.call_method1("_stream", (reader, writer, origin))?,
            ))
        }
    };
    let data = body.call_method0("encode")?;
    let write = writer.getattr("write")?;
    let headers = m.call_method1(
        "_headers",
        (
            status,
            "application/json",
            origin,
            core::http_length(data.len()?),
        ),
    )?;
    let wire = headers.add("\r\n")?.call_method0("encode")?.add(data)?;
    write.call1((wire,))?;
    match writer.call_method0("drain") {
        Ok(aw) => Ok((Some("drain"), aw)),
        Err(e) if e.is_instance_of::<PyConnectionError>(py) => http_close(writer),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn feed_handle<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    reader: &Obj<'py>,
    writer: &Obj<'py>,
    phase: &Obj<'py>,
    value: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<HttpStep<'py>> {
    let py = ctx.py();
    if phase.is_none() {
        if !error.is_none() {
            return http_read_error(ctx, writer, PyErr::from_value(error.clone()));
        }
        let wait = ctx.getattr("asyncio")?.getattr("wait_for")?;
        let aw = reader.call_method1("readuntil", (PyBytes::new(py, b"\r\n\r\n"),))?;
        return Ok((Some("read"), wait.call1((aw, 10))?));
    }
    if !error.is_none() {
        let err = PyErr::from_value(error.clone());
        if phase.eq("read")? {
            return http_read_error(ctx, writer, err);
        }
        if !phase.eq("drain")? || !err.is_instance_of::<PyConnectionError>(py) {
            return Err(err);
        }
        // Run close outside the suppressed drain exception's context.
        return Ok((Some("drain"), py.None().into_bound(py)));
    }
    if phase.eq("read")? {
        http_reply(ctx, m, reader, writer, value)
    } else if phase.eq("drain")? {
        http_close(writer)
    } else if phase.eq("stream")? {
        Ok((None, value.clone()))
    } else {
        Err(PyValueError::new_err("invalid feed continuation"))
    }
}

#[pyfunction]
fn feed_start<'py>(ctx: &Obj<'py>, m: &Obj<'py>, port: &Obj<'py>) -> PyResult<Obj<'py>> {
    let host = core::stream_host(m.getattr("mode")?.eq("lan")?);
    let start = ctx.getattr("asyncio")?.getattr("start_server")?;
    let callback = m.getattr("handle")?;
    let kw = PyDict::new(ctx.py());
    kw.set_item("limit", ctx.getattr("MAX_REQUEST")?)?;
    start.call((callback, host, port), Some(&kw))
}

#[pyfunction]
fn feed_started<'py>(m: &Obj<'py>, srv: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let socket = srv.getattr("sockets")?.get_item(0)?;
    m.setattr("port", socket.call_method0("getsockname")?.get_item(1)?)?;
    Ok((srv.clone(), m.getattr("port")?))
}

// This pair belongs to the coroutine. Both handles must exist before the
// coroutine takes responsibility for cancelling and removing them.
#[pyfunction]
fn feed_stream<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    reader: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let queue = ctx.getattr("asyncio")?.call_method0("Queue")?;
    m.getattr("_streams")?.call_method1("add", (&queue,))?;
    let ensure = ctx.getattr("asyncio")?.getattr("ensure_future")?;
    let gone = ensure.call1((reader.call_method1("read", (1,))?,))?;
    Ok((queue, gone))
}

fn stream_data<'py>(ctx: &Obj<'py>, task: &Obj<'py>) -> PyResult<Obj<'py>> {
    use core::{STREAM_PREFIX, STREAM_SUFFIX};
    let py = ctx.py();
    let dumps = ctx.getattr("json")?.getattr("dumps")?;
    let json = dumps.call1((task.call_method0("result")?,))?;
    // Write the usual UTF-8 payload directly into the outgoing bytes object.
    if let Ok(s) = json.cast_exact::<PyString>() {
        if let Ok(s) = s.to_str() {
            let len = STREAM_PREFIX.len() + s.len() + STREAM_SUFFIX.len();
            return Ok(PyBytes::new_with(py, len, |buf| {
                let (head, rest) = buf.split_at_mut(STREAM_PREFIX.len());
                let (body, tail) = rest.split_at_mut(s.len());
                head.copy_from_slice(STREAM_PREFIX);
                body.copy_from_slice(s.as_bytes());
                tail.copy_from_slice(STREAM_SUFFIX);
                Ok(())
            })?
            .into_any());
        }
    }
    // Custom codecs can return format-aware objects or unpaired surrogates.
    intern!(py, "data: {}\n\n")
        .call_method1("format", (json,))?
        .call_method0("encode")
}

// None opens the stream. A pending queue future identifies a wait result.
// The session itself marks a completed drain, so no old future is retained.
#[pyfunction]
fn feed_stream_step<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    writer: &Obj<'py>,
    origin: &Obj<'py>,
    session: &Obj<'py>,
    phase: &Obj<'py>,
    reply: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let py = ctx.py();
    let queue = session.get_item(0)?;
    let gone = session.get_item(1)?;
    if phase.is_none() {
        let header = m.call_method1(
            "_headers",
            (
                "200 OK",
                "text/event-stream",
                origin,
                "Connection: keep-alive\r\n",
            ),
        )?;
        writer.call_method1("write", (header.add("\r\n")?.call_method0("encode")?,))?;
        if m.getattr("pose")?.is_truthy()? {
            queue.call_method1("put_nowait", (m.getattr("pose")?,))?;
        }
    } else if !phase.is(session) {
        let (done, _pending) = reply.extract::<(Obj<'py>, Obj<'py>)>()?;
        let event = core::stream_event(done.contains(phase)?, || {
            phase.call_method0("cancel")?;
            gone.call_method0("done")?.is_truthy()
        })?;
        let bytes = match event {
            core::StreamEvent::Data => stream_data(ctx, phase)?,
            core::StreamEvent::Heartbeat => PyBytes::new(py, core::STREAM_HEARTBEAT).into_any(),
            core::StreamEvent::End => return Ok(None),
        };
        writer.call_method1("write", (bytes,))?;
        return Ok(Some((writer.call_method0("drain")?, session.clone())));
    }

    if gone.call_method0("done")?.is_truthy()? {
        return Ok(None);
    }
    let ensure = ctx.getattr("asyncio")?.getattr("ensure_future")?;
    let next = ensure.call1((queue.call_method0("get")?,))?;
    let wait = ctx.getattr("asyncio")?.getattr("wait")?;
    let kw = PyDict::new(py);
    kw.set_item("timeout", ctx.getattr("KEEPALIVE_S")?)?;
    kw.set_item(
        "return_when",
        ctx.getattr("asyncio")?.getattr("FIRST_COMPLETED")?,
    )?;
    Ok(Some((wait.call(((&next, gone),), Some(&kw))?, next)))
}

#[pyfunction]
fn feed_stream_io_error(error: &Obj<'_>) -> bool {
    error.is_instance_of::<PyOSError>()
}

#[pyfunction]
fn feed_stream_close(m: &Obj<'_>, writer: &Obj<'_>, session: &Obj<'_>) -> PyResult<()> {
    session.get_item(1)?.call_method0("cancel")?;
    m.getattr("_streams")?
        .call_method1("discard", (session.get_item(0)?,))?;
    writer.call_method0("close")?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FEED_ABI", 1)?;
    m.add_function(wrap_pyfunction!(feed_init, m)?)?;
    m.add_function(wrap_pyfunction!(feed_publish, m)?)?;
    m.add_function(wrap_pyfunction!(feed_host_ok, m)?)?;
    m.add_function(wrap_pyfunction!(feed_headers, m)?)?;
    m.add_function(wrap_pyfunction!(feed_handle, m)?)?;
    m.add_function(wrap_pyfunction!(feed_start, m)?)?;
    m.add_function(wrap_pyfunction!(feed_started, m)?)?;
    m.add_function(wrap_pyfunction!(feed_stream, m)?)?;
    m.add_function(wrap_pyfunction!(feed_stream_step, m)?)?;
    m.add_function(wrap_pyfunction!(feed_stream_io_error, m)?)?;
    m.add_function(wrap_pyfunction!(feed_stream_close, m)?)?;
    Ok(())
}
