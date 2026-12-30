//! Process counters for the memory watchdog, worker pools and performance reports.
//! Read each counter on demand. A child may exit between any two queries.
use pyo3::prelude::*;

#[cfg(not(windows))]
mod linux;
#[cfg(not(windows))]
mod read;
#[cfg(windows)]
mod win;

#[cfg(not(windows))]
fn optional<T>(value: Result<T, linux::Error>) -> PyResult<Option<T>> {
    match value {
        Ok(v) => Ok(Some(v)),
        Err(linux::Error::Invalid) => Ok(None),
        // Python's status and statm readers distinguish a missing word from a bad number.
        Err(linux::Error::NoField) => Err(pyo3::exceptions::PyIndexError::new_err(
            "list index out of range",
        )),
    }
}

#[pyfunction]
fn process_memory(private: bool, weight: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
    #[cfg(not(windows))]
    {
        let Some((rss, swap)) = optional(read::own(&read::Proc, private))? else {
            return Ok(None);
        };
        let factor = weight.call0()?.extract()?;
        Ok(Some(crate::membudget::ram_counted_mb(rss, swap, factor)))
    }
    #[cfg(windows)]
    {
        let _ = (private, weight);
        Ok(win::own(&win::Kernel).map(|(_, committed)| win::mb(committed)))
    }
}

#[pyfunction]
fn process_resident() -> PyResult<Option<f64>> {
    #[cfg(not(windows))]
    {
        optional(read::resident(&read::Proc))
    }
    #[cfg(windows)]
    {
        Ok(win::own(&win::Kernel).map(|(rss, _)| win::mb(rss)))
    }
}

#[pyfunction]
fn process_pool(pid: u32) -> PyResult<Option<f64>> {
    #[cfg(not(windows))]
    {
        optional(read::pool(&read::Proc, pid))
    }
    #[cfg(windows)]
    {
        Ok(win::usage(&win::Kernel, pid).and_then(|(_, private)| private))
    }
}

#[pyfunction]
#[pyo3(signature=(pid,handle=None))]
fn process_birth(pid: u32, handle: Option<usize>) -> Option<u64> {
    #[cfg(not(windows))]
    {
        let _ = handle;
        read::birth(&read::Proc, pid)
    }
    #[cfg(windows)]
    {
        win::birth(&win::Kernel, pid, handle)
    }
}

#[cfg(not(windows))]
#[pyfunction]
fn process_pss(py: Python<'_>, pid: u32) -> Option<f64> {
    // The kernel walks every mapping of the process for this file (many ms at 1-2 GB): not under the interpreter lock,
    // the server's other threads go on.
    py.detach(|| read::report(&read::Proc, pid))
}

#[cfg(not(windows))]
#[pyfunction]
fn process_pss_parts(py: Python<'_>, pid: u32) -> Option<(f64, f64)> {
    py.detach(|| read::parts(&read::Proc, pid))
}

#[cfg(windows)]
#[pyfunction]
fn process_win_memory() -> Option<(usize, usize)> {
    win::own(&win::Kernel)
}

#[cfg(windows)]
#[pyfunction]
fn process_win_usage(pid: u32) -> Option<(Option<f64>, Option<f64>)> {
    win::usage(&win::Kernel, pid)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROCESS_READINGS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(process_memory, m)?)?;
    m.add_function(wrap_pyfunction!(process_resident, m)?)?;
    m.add_function(wrap_pyfunction!(process_pool, m)?)?;
    m.add_function(wrap_pyfunction!(process_birth, m)?)?;
    #[cfg(not(windows))]
    {
        m.add_function(wrap_pyfunction!(process_pss, m)?)?;
        m.add_function(wrap_pyfunction!(process_pss_parts, m)?)?;
    }
    #[cfg(windows)]
    {
        m.add_function(wrap_pyfunction!(process_win_memory, m)?)?;
        m.add_function(wrap_pyfunction!(process_win_usage, m)?)?;
    }
    Ok(())
}
