//! Temporary server bindings. The adapter owns the daemon and supplies its
//! interruptible clock. The heap provider is optional for injected allocators.
use super::{configure, interval, os, Heap, Timer};
use pyo3::{
    exceptions::{PyException, PyOSError, PyOverflowError},
    prelude::*,
};

enum Allocator {
    Native,
    Provider(Py<PyAny>),
}

fn linux_heap(platform: &str, provider: Option<&Bound<'_, PyAny>>) -> PyResult<Option<Allocator>> {
    if !platform.starts_with("linux") {
        return Ok(None);
    }
    match provider {
        Some(get) => {
            let heap = get.call0()?;
            Ok(if !heap.is_none() && heap.hasattr("malloc_trim")? {
                Some(Allocator::Provider(heap.unbind()))
            } else {
                None
            })
        }
        None => Ok(os::GLIBC.then_some(Allocator::Native)),
    }
}

struct Context<'a, 'py>(Python<'py>, &'a Allocator);

impl Heap for Context<'_, '_> {
    type Error = PyErr;
    fn option(&self, key: i32, value: i32) -> PyResult<()> {
        match self.1 {
            Allocator::Native => os::option(key, value),
            Allocator::Provider(heap) => {
                heap.call_method1(self.0, "mallopt", (key, value))?;
            }
        }
        Ok(())
    }
    fn background_trim(&self) -> PyResult<bool> {
        match self.trim() {
            Ok(()) => Ok(true),
            Err(e) if e.is_instance_of::<PyException>(self.0) => Ok(false),
            Err(e) => Err(e),
        }
    }
}

impl Context<'_, '_> {
    fn trim(&self) -> PyResult<()> {
        match self.1 {
            Allocator::Native => self.0.detach(os::trim),
            Allocator::Provider(heap) => {
                heap.call_method1(self.0, "malloc_trim", (0,))?;
            }
        }
        Ok(())
    }
}

#[pyclass]
struct TrimLoop {
    timer: Timer,
    small: bool,
    heap: Allocator,
}

#[pymethods]
impl TrimLoop {
    #[getter]
    fn interval(&self) -> f64 {
        interval(self.small)
    }

    // Return to the adapter between ticks. Sleeping on a PyO3 frame would
    // keep the exit guard waiting for the entire shutdown timeout.
    fn __call__(&mut self, py: Python<'_>) -> PyResult<bool> {
        let time = py.import("time")?;
        self.timer.tick(self.small, &Context(py, &self.heap), || {
            time.call_method0("process_time")?.extract::<f64>()
        })
    }
}

#[pyfunction]
fn worker_allocator(
    py: Python<'_>,
    platform: &str,
    running: bool,
    small: bool,
    provider: Option<&Bound<'_, PyAny>>,
) -> PyResult<Option<TrimLoop>> {
    if running {
        return Ok(None);
    }
    let Some(heap) = linux_heap(platform, provider)? else {
        return Ok(None);
    };
    if let Err(e) = configure(&Context(py, &heap), small) {
        if !e.is_instance_of::<PyException>(py) {
            return Err(e);
        }
    }
    Ok(Some(TrimLoop {
        small,
        heap,
        timer: Timer::default(),
    }))
}

#[pyfunction]
fn worker_trim(
    py: Python<'_>,
    platform: &str,
    enabled: &str,
    provider: Option<&Bound<'_, PyAny>>,
) -> PyResult<()> {
    if let Some(heap) = linux_heap(platform, provider)? {
        Context(py, &heap).trim()?;
    } else if platform == "win32" && enabled != "0" {
        py.detach(os::compact);
    }
    Ok(())
}

#[pyfunction]
fn worker_lower(
    py: Python<'_>,
    platform: &str,
    nice: &Bound<'_, PyAny>,
    worker: bool,
) -> PyResult<Option<String>> {
    if !nice.is_truthy()? || nice.le(0)? {
        return Ok(None);
    }
    if platform.starts_with("linux") {
        // Keep Python int's truncation, exceptions and checked C int range.
        let delta = py
            .import("builtins")?
            .getattr("int")?
            .call1((nice,))?
            .extract::<i32>()
            .map_err(|e| {
                if e.is_instance_of::<PyOverflowError>(py) {
                    PyOverflowError::new_err("Python int too large to convert to C int")
                } else {
                    e
                }
            })?;
        os::nice(delta)?;
        return Ok(Some(format!("nice +{delta}")));
    }
    if platform != "win32" || worker {
        return Ok(None);
    }
    if !os::below_normal() {
        return Err(PyOSError::new_err("SetPriorityClass(below normal) failed"));
    }
    Ok(Some("below normal".into()))
}

#[pyfunction]
fn worker_raise(platform: &str) -> PyResult<Option<&'static str>> {
    if platform != "win32" {
        return Ok(None);
    }
    if !os::raise_thread() {
        return Err(PyOSError::new_err("SetThreadPriority(above normal) failed"));
    }
    Ok(Some("thread above normal"))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ALLOCATOR_ABI", 1)?;
    m.add_function(wrap_pyfunction!(worker_allocator, m)?)?;
    m.add_function(wrap_pyfunction!(worker_trim, m)?)?;
    m.add_function(wrap_pyfunction!(worker_lower, m)?)?;
    m.add_function(wrap_pyfunction!(worker_raise, m)?)?;
    Ok(())
}
