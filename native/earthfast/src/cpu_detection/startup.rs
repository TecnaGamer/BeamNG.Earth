//! Temporary host adapter for the process-local startup snapshot and its callbacks.
//! Keep the original objects, including the shared core grouping and cached Split.
use super::assignment::{assign, Outcome};
use pyo3::{
    exceptions::{PyOSError, PyValueError},
    prelude::*,
    types::PyDict,
};

#[pyfunction]
fn cpu_set_whole(py: Python<'_>, cp: &Bound<'_, PyAny>, cpus: &Bound<'_, PyAny>) -> PyResult<bool> {
    let write = || -> PyResult<bool> {
        if cp.getattr("WIN")?.is_truthy()? {
            cp.call_method1("_win_set", (py.None(), cpus))?.is_truthy()
        } else {
            cp.getattr("os")?
                .call_method1("sched_setaffinity", (0, cpus))?;
            Ok(true)
        }
    };
    match write() {
        Ok(false) => Ok(false),
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok(false)
        }
        Err(e) => Err(e),
        Ok(true) => cp.call_method0("_affinity")?.eq(py
            .import("builtins")?
            .getattr("frozenset")?
            .call1((cpus,))?),
    }
}

#[pyfunction]
fn cpu_start_split<'py>(
    py: Python<'py>,
    cp: &Bound<'py, PyAny>,
    share: &Bound<'py, PyAny>,
    read: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    // No conversion or OS probe is allowed on a second call.
    let start = cp.getattr("_START")?.cast_into::<PyDict>()?;
    if let Some(result) = start.get_item("split")? {
        return Ok(result);
    }
    let publish = |result: Bound<'py, PyAny>| -> PyResult<_> {
        start.set_item("split", &result)?;
        Ok(result)
    };
    let snap = cp.call_method1("_snapshot", (read,))?;
    let original = snap.getattr("cpus")?;
    let fast = cp.getattr("FAST")?.cast_into::<PyDict>()?;
    let info = cp.getattr("INFO")?.cast_into::<PyDict>()?;
    start.clear();
    start.set_item("cpus", &original)?;
    fast.clear();
    let d = cp.call_method1("decide", (&snap,))?;
    let action = d.get_item(0)?.extract::<String>()?;
    let why = d.get_item(1)?;
    let cores = d.get_item(2)?;
    if action == "leave" {
        info.clear();
        info.set_item("source", why)?;
        info.set_item("mode", cp.call_method0("core_class")?)?;
        info.set_item(
            "how",
            "not applied (CPU Sets on the server: its hard mask would beat them)",
        )?;
        info.set_item("cores", if cores.is_none() { 0 } else { cores.len()? })?;
        info.set_item("fast", 0)?;
        info.set_item("slow", 0)?;
        return publish(cp.getattr("NO_SPLIT")?);
    }
    // Recover only planning and cap OS errors here. An error from pin_self
    // below must retain the plan. A snapshot error propagates to the caller.
    let plan = || -> PyResult<_> {
        let k = PyDict::new(py);
        k.set_item("classes", action == "classes")?;
        k.set_item("why", &why)?;
        k.set_item("cores", &cores)?;
        k.set_item("detected", d.get_item(3)?)?;
        let mut p = cp.call_method("plan", (share, read), Some(&k))?;
        let server = p.getattr("server")?;
        let game = p.getattr("game")?;
        if p.getattr("fast")?.is_truthy()?
            && server.is_truthy()?
            && !(game.is_truthy()?
                && server.call_method1("isdisjoint", (&game,))?.is_truthy()?
                && server.call_method1("union", (&game,))?.eq(&original)?)
        {
            k.set_item("classes", false)?;
            k.set_item("why", "the plan does not partition the CPU set: one class")?;
            k.del_item("detected")?;
            p = cp.call_method("plan", (share, read), Some(&k))?;
        }
        let cpus = if p.getattr("game")?.is_truthy()? {
            p.getattr("server")?
        } else {
            py.None().into_bound(py)
        };
        let cap = cp.call_method1("native_threads", (cpus, p.getattr("cores")?))?;
        Ok((p, cap))
    };
    let (p, cap) = match plan() {
        Ok(pair) => pair,
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            return publish(
                cp.call_method1("Split", (py.None(), py.None(), py.None(), e.value(py)))?,
            )
        }
        Err(e) => return Err(e),
    };
    let server = p.getattr("server")?;
    info.clear();
    info.call_method1("update", (p.getattr("info")?,))?;
    let mut err = py.None().into_bound(py);
    if server.is_truthy()? {
        let selected = p.getattr("fast")?;
        if selected.is_truthy()? {
            let result = assign(
                &server,
                &original,
                |mask| cp.call_method1("_set_whole", (mask,))?.is_truthy(),
                || {
                    let now = cp.call_method0("_affinity")?;
                    if now.is_truthy()? {
                        now.try_iter()?.map(|id| id?.extract()).collect()
                    } else {
                        Ok(Vec::new())
                    }
                },
            )?;
            if result == Outcome::Applied {
                fast.set_item("cpus", selected)?;
            } else {
                let how = info
                    .get_item("how")?
                    .map(|s| s.extract::<String>())
                    .transpose()?
                    .unwrap_or_default();
                if let Outcome::Unconfirmed(message) = result {
                    info.set_item(
                        "how",
                        how + "; not applied and the start set not confirmed back",
                    )?;
                    err = PyOSError::new_err(message)
                        .into_value(py)
                        .into_bound(py)
                        .into_any();
                } else {
                    info.set_item(
                        "how",
                        how + "; not applied (the CPU set did not read back): no split",
                    )?;
                }
                return publish(cp.call_method1("Split", (py.None(), py.None(), py.None(), err))?);
            }
        } else if let Err(e) = cp.call_method1("pin_self", (&server,)) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
            err = e.value(py).clone().into_any();
        }
        start.set_item("cores", p.getattr("cores")?)?;
    }
    publish(cp.call_method1("Split", (server, p.getattr("game")?, cap, err))?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CPU_START_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cpu_start_split, m)?)?;
    m.add_function(wrap_pyfunction!(cpu_set_whole, m)?)
}
