//! Scheduler control and warm-ahead hints shared with block workers.
mod core;
use pyo3::class::gc::{PyTraverseError, PyVisit};
use pyo3::exceptions::{
    PyAttributeError, PyException, PyIndexError, PyKeyError, PyOSError, PyTypeError, PyValueError,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList};
use std::path::PathBuf;
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn host_thread_range(cpus: usize, cap: &Obj<'_>) -> PyResult<(usize, usize)> {
    let cap = if cap.call_method0("isdigit")?.is_truthy()? {
        cap.py()
            .get_type::<PyInt>()
            .call1((cap,))?
            .extract::<usize>()
            .unwrap_or(usize::MAX)
    } else {
        0
    };
    Ok(core::thread_range(cpus, cap))
}

#[pyfunction]
fn host_scheduler_summary(stats: &Obj<'_>) -> PyResult<Option<String>> {
    let mut classes = Vec::new();
    for (name, c) in stats.get_item("classes")?.cast::<PyDict>()?.iter() {
        let done = c.get_item("done")?.extract()?;
        let failed = c.get_item("failed")?.extract()?;
        let dropped = c.get_item("dropped")?.extract()?;
        let refused = c.get_item("refused")?.extract()?;
        if done == 0 && failed == 0 && dropped == 0 && refused == 0 {
            continue;
        }
        let late = if let Some(p50) = c.get_item("lateP50")?.extract()? {
            Some((
                p50,
                c.get_item("lateP95")?.extract()?,
                c.get_item("lateMax")?.extract()?,
                c.get_item("missed")?.extract()?,
            ))
        } else {
            None
        };
        classes.push(core::Class {
            name: name.extract()?,
            done,
            failed,
            dropped,
            refused,
            late,
            wait: c.get_item("waitP95")?.extract()?,
        });
    }
    if classes.is_empty() {
        return Ok(None);
    }
    Ok(Some(core::summary(
        stats.get_item("target")?.extract()?,
        stats.get_item("baseMs")?.extract()?,
        stats.get_item("psi")?.extract()?,
        classes,
    )))
}

#[pyclass(module = "earthfast")]
struct WarmBoardState(core::Latest<Py<PyAny>>);

#[pymethods]
impl WarmBoardState {
    #[new]
    fn new() -> Self {
        Self(core::Latest::new())
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.0.item)
    }
    fn __clear__(&mut self) {
        self.0.item = None;
    }

    fn offer(&mut self, item: Py<PyAny>) -> bool {
        self.0.offer(item)
    }

    fn write(slf: &Bound<'_, Self>, path: PathBuf) -> PyResult<()> {
        // Release the slot before conversion and the filesystem work.
        // A newer offer can queue the next write during either phase.
        let (seq, item) = slf.try_borrow_mut()?.0.take();
        let py = slf.py();
        let Some(item) = item.filter(|v| !v.is_none(py)) else {
            return Ok(());
        };
        let item = item.bind(py);
        let id = item.get_item(0)?;
        let aid = if id.is_none() {
            None
        } else {
            Some(integer(&id)?)
        };
        let lat = number(&item.get_item(1)?)?;
        let lon = number(&item.get_item(2)?)?;
        let keys = item.get_item(3)?;
        let mut cells = Vec::with_capacity(keys.len().unwrap_or(0));
        for k in keys.try_iter()? {
            let k = k?;
            cells.push((
                integer(&k.get_item(0)?)?,
                integer(&k.get_item(1)?)?,
                integer(&k.get_item(2)?)?,
            ));
        }
        let read_only = item.len()? > 4 && item.get_item(4)?.is_truthy()?;
        let record = core::Record {
            aid,
            lat,
            lon,
            keys: cells,
            read_only,
        };
        py.detach(move || {
            let out = record.encode(seq, super::pyjson::push_f64);
            core::publish(&path, seq, &out);
        });
        Ok(())
    }
}

fn integer(v: &Obj<'_>) -> PyResult<i64> {
    if v.is_exact_instance_of::<PyInt>() {
        v.extract()
    } else {
        v.py().get_type::<PyInt>().call1((v,))?.extract()
    }
}

fn number(v: &Obj<'_>) -> PyResult<f64> {
    if v.is_exact_instance_of::<PyFloat>() {
        v.extract()
    } else {
        v.py().get_type::<PyFloat>().call1((v,))?.extract()
    }
}

/// Keep CPython's JSON number decoding for existing worker files, including
/// special floats. Build only the CellKey objects the planner actually uses.
fn decode<'py>(py: Python<'py>, data: &str) -> PyResult<Obj<'py>> {
    let d = py.import("json")?.call_method1("loads", (data,))?;
    let factory = py.import("mapcells")?.getattr("CellKey")?;
    let keys = PyList::empty(py);
    for k in d.get_item("keys")?.try_iter()? {
        let k = k?;
        keys.append(factory.call1((
            integer(&k.get_item(0)?)?,
            integer(&k.get_item(1)?)?,
            integer(&k.get_item(2)?)?,
        ))?)?;
    }
    let got = (
        d.get_item("aid")?,
        number(&d.get_item("lat")?)?,
        number(&d.get_item("lon")?)?,
        keys,
        vec![d.call_method1("get", ("readOnly",))?.is_truthy()?],
    );
    Ok(got.into_pyobject(py)?.into_any())
}

#[pyfunction]
fn read_warm_board<'py>(path: PathBuf, seen: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = seen.py();
    let unchanged = || Ok((py.None().into_bound(py), seen.clone()));
    let Ok(mark) = py.detach(|| core::mark(&path)) else {
        return unchanged();
    };
    if seen.eq(mark)? {
        return unchanged();
    }
    let Ok(data) = py.detach(|| std::fs::read_to_string(&path)) else {
        return unchanged();
    };
    match decode(py, &data) {
        Ok(got) => Ok((got, mark.into_pyobject(py)?.into_any())),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyIndexError>(py) =>
        {
            unchanged()
        }
        Err(e) => Err(e),
    }
}

fn optional<'py>(o: &Obj<'py>, name: &str) -> PyResult<Option<Obj<'py>>> {
    match o.getattr(name) {
        Ok(v) => Ok((!v.is_none()).then_some(v)),
        Err(e) if e.is_instance_of::<PyAttributeError>(o.py()) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn warm_next<'py>(want: &Obj<'py>, read_only: bool) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    for pair in want.try_iter()? {
        let pair = pair?;
        let g = pair.get_item(0)?;
        let k = pair.get_item(1)?;
        if g.call_method1("planned", (&k,))?.is_truthy()? {
            continue;
        }
        let Some(cache) = optional(&g, "shared")? else {
            return Ok(Some((g, k)));
        };
        let (Some(has), Some(busy)) = (optional(&cache, "has")?, optional(&cache, "busy")?) else {
            return Ok(Some((g, k)));
        };
        let probe = |f: &Obj<'_>| f.call1((&k,))?.is_truthy();
        match core::available(read_only, || probe(&has), || probe(&busy)) {
            Ok(false) => continue,
            Err(e) if !e.is_instance_of::<PyException>(want.py()) => return Err(e),
            _ => return Ok(Some((g, k))),
        }
    }
    Ok(None)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("HOST_CONTROL_ABI", 1)?;
    m.add_class::<WarmBoardState>()?;
    m.add_function(wrap_pyfunction!(host_thread_range, m)?)?;
    m.add_function(wrap_pyfunction!(host_scheduler_summary, m)?)?;
    m.add_function(wrap_pyfunction!(read_warm_board, m)?)?;
    m.add_function(wrap_pyfunction!(warm_next, m)?)
}
