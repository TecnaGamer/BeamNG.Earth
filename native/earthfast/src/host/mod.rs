//! The game connection owned by Rust (the Rust port's phase 1: .claude/work/rust-port-plan-2026-11-15.md section 4):
//! the listening socket, the reads and the framing, the outgoing queue and the writes run on threads of their own,
//! without the GIL; Python's asyncio loop (protocol.HostServer / HostStream) takes what came in batches and runs the
//! handlers unchanged (the "Python lane").
//!
//! Threads (std, blocking sockets; a handful of connections: the game, the launcher's readiness probe, tools):
//!   bnge-io        accepts (TCP_NODELAY on each connection, as asyncio sets it)
//!   bnge-rd-N      reads connection N's frames into the inbox
//!   bnge-wr-N      writes connection N's queue
//!   bnge-watch     logs a stalled lane ("python lane: N frames waiting X s"): the only thread that takes the GIL
//! The hand-over needs no GIL: the first event into an empty inbox writes one byte to a local socket pair whose other
//! end the event loop reads (as it reads any socket: one wake, as asyncio's own reads cost); the loop then takes
//! everything that came (Host.take), so what comes while it is busy waits in one batch. Frames reach Python in the
//! order read, per connection; connections are independent.
mod matslots;
mod leases;
mod blockfiles;
mod credits;
mod deckspans;
mod deck_guard;
mod shapes;
mod staging;
mod restore;
mod restore_tiles;
mod renewal;
mod pose;
mod bridge_steps;
mod bridge_grid;
mod pose_view;
mod bridgelane;
mod bridge_pick;
pub mod farstate;
pub mod msgs;
pub mod pyjob;
pub mod pyjson;
pub mod sched;
mod control;
mod pool;
mod profiler;
mod profiler_rows;
mod requests;
mod stream;
mod worldhello;
mod trackers;

use std::io::Write;
use std::net::{SocketAddr, TcpListener, ToSocketAddrs};
#[cfg(windows)]
use std::net::TcpStream;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use earth_transport::{self as transport, Ev, Options, StartError, WireCore};
use pyo3::exceptions::{PyOSError, PyRuntimeError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};


#[cfg(unix)]
type WakeSocket = std::os::unix::net::UnixStream;
#[cfg(windows)]
type WakeSocket = TcpStream;

/// The wake pair: (this end, the event loop's end owned until take_wake).
#[cfg(unix)]
fn wake_pair() -> std::io::Result<(Box<dyn Write + Send>, WakeSocket)> {
    let (a, b) = std::os::unix::net::UnixStream::pair()?;
    a.set_nonblocking(true)?;
    Ok((Box::new(a), b))
}

#[cfg(windows)]
fn wake_pair() -> std::io::Result<(Box<dyn Write + Send>, WakeSocket)> {
    // (no socketpair on Windows: two loopback TCP ends, the accepted one checked to be ours)
    let l = TcpListener::bind("127.0.0.1:0")?;
    let a = TcpStream::connect(l.local_addr()?)?;
    let mine = a.local_addr()?;
    for _ in 0..8 {
        let (b, peer) = l.accept()?;
        if peer == mine {
            a.set_nodelay(true)?;
            a.set_nonblocking(true)?;
            return Ok((Box::new(a), b));
        }
    }
    Err(std::io::Error::new(std::io::ErrorKind::Other, "host: the wake pair's connection was not ours"))
}


struct Logger(Option<Py<PyAny>>);

impl Logger {
    fn warn(&self, n: usize, waited: f64) {
        if let Some(logger) = self.0.as_ref() {
            let _ = Python::try_attach(|py| {
                let _ = logger.bind(py).call_method1("warning", ("python lane: %d frames waiting %.1f s", n, waited));
            });
        }
    }
}

impl Drop for Logger {
    fn drop(&mut self) {
        // Release while attached. The interpreter may already be finalizing.
        if Python::try_attach(|_py| drop(self.0.take())).is_none() {
            std::mem::forget(self.0.take());
        }
    }
}

/// The listening socket and its threads (earthfast.Host).
#[pyclass(module = "earthfast", frozen)]
pub struct Host {
    core: transport::Host,
    wake: Mutex<Option<WakeSocket>>,
}

fn bind(host: &str, port: u16) -> PyResult<TcpListener> {
    let fail = |e: std::io::Error| {
        let (errno, text) = transport::os_error(&e);
        // (asyncio's text: "[Errno 98] error while attempting to bind on address ('127.0.0.1', 47613): address
        // already in use")
        let what = format!("error while attempting to bind on address ('{host}', {port}): {}", text.to_lowercase());
        match errno {
            Some(n) => PyOSError::new_err((n, what)),
            None => PyOSError::new_err(what),
        }
    };
    let addrs: Vec<SocketAddr> = (host, port).to_socket_addrs().map_err(fail)?.collect();
    let mut last = None;
    for a in addrs {
        // (std sets SO_REUSEADDR on Unix and not on Windows, as asyncio.start_server does)
        match TcpListener::bind(a) {
            Ok(l) => return Ok(l),
            Err(e) => last = Some(e),
        }
    }
    Err(fail(last.unwrap_or_else(|| std::io::Error::new(std::io::ErrorKind::AddrNotAvailable, "no address"))))
}

#[pymethods]
impl Host {
    /// Host(host, port, logger, raise_threads=False, merge=True, record=None, record_out=False): binds at once (an
    /// OSError with its errno as asyncio.start_server raises it) and starts accepting. take_wake() gives the event
    /// loop's end of the wake pair (once); each byte on it means: take(). logger: a logging.Logger for the stall line.
    #[new]
    #[pyo3(signature = (host, port, logger, raise_threads=false, merge=true, record=None, record_out=false))]
    fn new(host: &str, port: u16, logger: Py<PyAny>, raise_threads: bool, merge: bool,
           record: Option<std::path::PathBuf>, record_out: bool) -> PyResult<Self> {
        let listener = bind(host, port)?;
        let (waker, wake) = wake_pair().map_err(|e| PyOSError::new_err(format!("host: no wake pair: {e}")))?;
        let logger = Logger(Some(logger));
        let core = transport::Host::start(listener, Options {
            raise_threads, merge, record, record_out, waker: Some(waker),
            on_stall: Some(Box::new(move |n, waited| logger.warn(n, waited))),
        }).map_err(|error| match error {
            StartError::Address(e) => PyOSError::new_err(e.to_string()),
            StartError::Accept(e) => PyRuntimeError::new_err(format!("host: no accept thread: {e}")),
            StartError::Watchdog(e) => PyRuntimeError::new_err(format!("host: no watchdog thread: {e}")),
        })?;
        Ok(Host { core, wake: Mutex::new(Some(wake)) })
    }

    #[getter]
    fn port(&self) -> u16 {
        self.core.port()
    }

    /// The event loop's end of the wake pair, a raw socket for socket.socket(fileno=...), which owns it from then on.
    fn take_wake(&self) -> PyResult<i64> {
        let wake = self.wake.lock().unwrap_or_else(|p| p.into_inner()).take()
            .ok_or_else(|| PyRuntimeError::new_err("host: the wake socket was taken already"))?;
        #[cfg(unix)]
        let fd = std::os::fd::IntoRawFd::into_raw_fd(wake);
        #[cfg(windows)]
        let fd = std::os::windows::io::IntoRawSocket::into_raw_socket(wake);
        Ok(fd as i64)
    }

    /// [(connection id, kind, value)]: everything that came since the last take, in order (poses merged, 1b). kind
    /// 0: a new connection, value its Wire; 1: a frame's payload (bytes); 2: the reading ended, value None (a clean
    /// EOF) or (errno or None, text, protocol error?); 3: the outgoing queue drained for a waiting drain() (None).
    /// Each frame's wait for the lane is counted now.
    fn take<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for e in self.core.take() {
            let item = match e {
                Ev::Connect(w) => {
                    let id = w.id;
                    (id, 0u8, Py::new(py, Wire { core: w })?.into_any())
                }
                Ev::Frame(id, data, _) => (id, 1u8, PyBytes::new(py, &data).into_any().unbind()),
                Ev::End(id, None) => (id, 2u8, py.None()),
                Ev::End(id, Some(e)) => {
                    (id, 2u8, (e.errno, e.text, e.protocol).into_pyobject(py)?.into_any().unbind())
                }
                Ev::Drained(id) => (id, 3u8, py.None()),
            };
            out.append(item)?;
        }
        Ok(out)
    }

    fn is_serving(&self) -> bool {
        self.core.is_serving()
    }

    /// Stops accepting (asyncio's Server.close): open connections stay.
    fn close(&self, py: Python<'_>) {
        py.detach(|| self.core.close());
    }

    /// Ends everything: stops accepting, aborts the connections, stops the watchdog and joins every thread (before
    /// the interpreter finalizes: protocol.py's atexit hook and earthd's main_async call it).
    fn shutdown(&self, py: Python<'_>) {
        py.detach(|| self.core.shutdown());
    }

    /// The host's numbers since the last stats(reset=True): frames and bytes in and out, each frame's wait for the
    /// Python lane (p50 / p99 / max ms), connections accepted, poses merged.
    #[pyo3(signature = (reset=false))]
    fn stats<'py>(&self, py: Python<'py>, reset: bool) -> PyResult<Bound<'py, PyDict>> {
        let s = self.core.stats(reset);
        let d = PyDict::new(py);
        d.set_item("frames_in", s.frames_in)?;
        d.set_item("bytes_in", s.bytes_in)?;
        d.set_item("frames_out", s.frames_out)?;
        d.set_item("bytes_out", s.bytes_out)?;
        d.set_item("connections", s.connections)?;
        d.set_item("waits", s.wait_n)?;
        d.set_item("merged", s.merged)?;
        d.set_item("wait_p50_ms", s.wait_p50_ms)?;
        d.set_item("wait_p99_ms", s.wait_p99_ms)?;
        d.set_item("wait_max_ms", s.wait_max_ms)?;
        Ok(d)
    }
}

/// One connection, as Python's protocol.HostStream sees it (earthfast.Wire).
#[pyclass(module = "earthfast", frozen)]
pub struct Wire {
    core: Arc<WireCore>,
}

#[pymethods]
impl Wire {
    #[getter]
    fn id(&self) -> u64 {
        self.core.id
    }

    /// Queues a frame's bytes (copied) for the writer thread; ignored once closing.
    fn write(&self, data: &[u8]) {
        self.core.write(data);
    }

    /// bytes queued and not yet in the socket (asyncio's transport.get_write_buffer_size())
    fn pending(&self) -> usize {
        self.core.pending()
    }

    fn is_closing(&self) -> bool {
        self.core.is_closing()
    }

    /// the connection is gone (aborted, failed, or closed and flushed): drain() raises
    fn lost(&self) -> bool {
        self.core.lost()
    }

    fn paused(&self) -> bool {
        self.core.paused()
    }

    /// true: the queue is over the high-water mark; a drained event (kind 3) comes once it is at the low one
    fn drain_wait(&self) -> bool {
        self.core.drain_wait()
    }

    fn close(&self) {
        self.core.close();
    }

    fn abort(&self) {
        self.core.abort();
    }

    fn peer(&self) -> (String, u16) {
        self.core.peer.clone()
    }

    /// The handler consumed a frame of n bytes (payload + header): the reader's flow control (READ_HIGH / READ_LOW).
    fn consumed(&self, n: usize) {
        self.core.consumed(n);
    }

    /// bytes read and not yet consumed by the handler
    fn unread(&self) -> usize {
        self.core.unread_bytes()
    }
}

/// test_host.py only: holds the GIL for `seconds` (a kernel that never releases it), to show the host's I/O moving
/// meanwhile.
#[pyfunction]
fn host_hold_gil(_py: Python<'_>, seconds: f64) {
    std::thread::sleep(Duration::from_secs_f64(seconds.clamp(0.0, 30.0)));
}

/// 1c: a host recording's records [(ns since the connection was accepted, bytes)] (tools/hostreplay.py).
#[pyfunction]
fn host_read_recording<'py>(py: Python<'py>, path: std::path::PathBuf) -> PyResult<Bound<'py, PyList>> {
    let recs = py.detach(|| transport::read_recording(&path)).map_err(|e| PyOSError::new_err(format!("{}: {e}", path.display())))?;
    let out = PyList::empty(py);
    for (ns, data) in recs {
        out.append((ns, PyBytes::new(py, &data)))?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Host>()?;
    m.add_class::<Wire>()?;
    m.add_function(wrap_pyfunction!(host_hold_gil, m)?)?;
    m.add_function(wrap_pyfunction!(host_read_recording, m)?)?;
    // phase 2a: pyjson, the PyJob executor, the messages made in Rust
    m.add_function(wrap_pyfunction!(pyjson::encode_frame, m)?)?;
    m.add_function(wrap_pyfunction!(pyjson::pyjson_dumps, m)?)?;
    m.add_function(wrap_pyfunction!(pyjson::pyjson_dumps_j, m)?)?;
    m.add_function(wrap_pyfunction!(pyjson::pyjson_round, m)?)?;
    pyjob::register(m)?;
    sched::register(m)?;
    msgs::register(m)?;
    farstate::register(m)?;
    control::register(m)?;
    pool::register(m)?;
    profiler::register(m)?;
    profiler_rows::register(m)?;
    requests::register(m)?;
    stream::register(m)?;
    worldhello::register(m)?;
    trackers::register(m)?;
    bridge_pick::register(m)?;
    renewal::register(m)?;
    bridge_grid::register(m)?;
    matslots::register(m)?;
    leases::register(m)?;
    blockfiles::register(m)?;
    credits::register(m)?;
    deck_guard::register(m)?;
    m.add_function(wrap_pyfunction!(shapes::prepare_shapes, m)?)?;
    m.add_function(wrap_pyfunction!(shapes::prepare_shape_files, m)?)?;
    staging::register(m)?;
    restore::register(m)?;
    m.add_function(wrap_pyfunction!(pose::connection_pose, m)?)?;
    m.add_function(wrap_pyfunction!(pose_view::pose_camera, m)?)?;
    m.add_function(wrap_pyfunction!(pose_view::pose_eye, m)?)?;
    m.add_function(wrap_pyfunction!(pose_view::pose_foci, m)?)?;
    Ok(())
}
