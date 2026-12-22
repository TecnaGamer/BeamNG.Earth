//! Bridge for latework.LateWork. The Condition protects queue updates, never
//! filesystem checks, prefetch, or builds. No worker state lives in a global.
mod core;
use self::core::{Admission, Change, Entry, Key, ResultKind};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyFunction, PyInt, PyList, PySet, PyTuple};

type Obj<'py> = Bound<'py, PyAny>;

fn key(k: &Obj<'_>) -> PyResult<Key> {
    let t = k.cast::<PyTuple>()?;
    let a = t.get_item(1)?.extract()?;
    let b = t.get_item(2)?.extract()?;
    Ok(if t.get_item(0)?.eq(intern!(k.py(), "g"))? {
        Key::Tile(a, b)
    } else {
        Key::Cell(a, b, t.get_item(3)?.extract()?)
    })
}

#[pyfunction]
fn late_name(k: &Obj<'_>) -> PyResult<String> {
    Ok(key(k)?.name())
}

#[pyfunction]
fn late_processes<'py>(env: &Obj<'py>, cpu_count: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = env.py();
    if env.is_truthy()? {
        // Python accepts e.g. Unicode digits and underscores in the override.
        return match py.get_type::<PyInt>().call1((env,)) {
            Ok(n) if n.gt(1)? => Ok(n),
            Err(e) if !e.is_instance_of::<PyValueError>(py) => Err(e),
            _ => Ok(1usize.into_pyobject(py)?.into_any()),
        };
    }
    Ok(core::default_workers(cpu_count.call0()?.extract()?)
        .into_pyobject(py)?
        .into_any())
}

fn distance(focus: &Obj<'_>, k: &Obj<'_>, id: Key, bias: f64) -> PyResult<f64> {
    if focus.is_none() {
        return Ok(0.);
    }
    let d = focus.call1((k,)).and_then(|x| {
        if x.is_exact_instance_of::<PyFloat>() {
            x.extract::<f64>()
        } else {
            x.py().get_type::<PyFloat>().call1((x,))?.extract::<f64>()
        }
    });
    match d {
        Ok(m) => Ok(id.distance(m, bias)),
        Err(e) if e.is_instance_of::<PyException>(focus.py()) => Ok(f64::INFINITY),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn late_distance(s: &Obj<'_>, k: &Obj<'_>, bias: f64) -> PyResult<f64> {
    distance(&s.getattr("where")?, k, key(k)?, bias)
}

type Item<'py> = (Obj<'py>, Obj<'py>);
fn rows<'py>(q: &Bound<'py, PyDict>) -> PyResult<Vec<Entry<Item<'py>>>> {
    // Snapshot references before any callbacks. Rank by the typed key so
    // comparisons do not need to cross the interpreter boundary.
    let mut rows = Vec::with_capacity(q.len());
    for (k, v) in q.iter() {
        rows.push(Entry {
            key: key(&k)?,
            distance: 0.,
            value: (k, v),
        });
    }
    Ok(rows)
}

fn sample(s: &Obj<'_>, rows: &mut [Entry<Item<'_>>], bias: f64, first: &Obj<'_>) -> PyResult<bool> {
    let mut unchanged = true;
    for row in rows {
        let focus = s.getattr(intern!(s.py(), "where"))?;
        unchanged &= focus.is(first);
        row.distance = distance(&focus, &row.value.0, row.key, bias)?;
    }
    Ok(unchanged)
}

#[pyfunction]
fn late_farthest<'py>(s: &Obj<'py>, bias: f64) -> PyResult<Option<Obj<'py>>> {
    let q = s.getattr("q")?.cast_into::<PyDict>()?;
    let mut rows = rows(&q)?;
    let first = s.getattr("where")?;
    if !first.is_none() {
        sample(s, &mut rows, bias, &first)?;
    }
    Ok(core::farthest(rows).map(|(k, _)| k))
}

fn increment(stats: &Obj<'_>, field: &str) -> PyResult<usize> {
    let n = stats.get_item(field)?.extract::<usize>()? + 1;
    stats.set_item(field, n)?;
    Ok(n)
}

fn entry(py: Python<'_>, tries: usize, due: f64) -> PyResult<Bound<'_, PyList>> {
    let row = PyList::empty(py);
    row.append(tries)?;
    row.append(due)?;
    Ok(row)
}

#[pyfunction]
fn late_note(s: &Obj<'_>, k: &Obj<'_>, limit: usize, bias: f64, clock: &Obj<'_>) -> PyResult<bool> {
    let q = s.getattr("q")?.cast_into::<PyDict>()?;
    match core::admit(q.contains(k)?, q.len(), limit) {
        Admission::Ignore => return Ok(false),
        Admission::Append => (),
        Admission::ReplaceFarthest => {
            if let Some(far) = late_farthest(s, bias)? {
                q.del_item(far)?;
            }
        }
    }
    q.set_item(k, entry(s.py(), 0, clock.call0()?.extract()?)?)?;
    increment(&s.getattr("stats")?, "noted")?;
    Ok(true)
}

#[pyfunction]
fn late_scan_due(s: &Obj<'_>, interval: f64, clock: &Obj<'_>) -> PyResult<bool> {
    if !core::scan_due(
        clock.call0()?.extract()?,
        s.getattr("scanned")?.extract()?,
        interval,
    ) {
        return Ok(false);
    }
    s.setattr("scanned", clock.call0()?)?;
    Ok(true)
}

#[pyfunction]
fn late_first(seen: &Bound<'_, PySet>, key: &Obj<'_>) -> PyResult<bool> {
    let n = seen.len();
    seen.add(key)?;
    Ok(seen.len() != n)
}

#[pyfunction]
fn late_ready(s: &Obj<'_>, k: &Obj<'_>) -> PyResult<bool> {
    let p = s.getattr("lidar")?;
    if p.is_none() {
        return Ok(true);
    }
    core::ready(
        s.call_method1("cells", (k,))?.try_iter()?,
        |c| p.call_method1("lidar_wanted", (c,))?.is_truthy(),
        |c| p.call_method1("lidar_on_disk", (c,))?.is_truthy(),
        |c| p.call_method1("prefetch_state", (c,))?.extract(),
        |todo| p.call_method1("prefetch", (todo,)).map(|_| ()),
    )
}

#[pyfunction]
fn late_pick<'py>(s: &Obj<'py>, bias: f64, far: f64, now: f64) -> PyResult<Option<Obj<'py>>> {
    let q = s.getattr("q")?.cast_into::<PyDict>()?;
    let busy = s.getattr("busy")?;
    let mut rows = rows(&q)?;
    let eligible = |(k, v): &Item<'_>| -> PyResult<bool> {
        Ok(v.get_item(1)?.extract::<f64>()? <= now && !busy.contains(k)?)
    };
    let first = s.getattr(intern!(s.py(), "where"))?;
    if first.is_none() && far >= 0. {
        return Ok(core::unfocused(rows, eligible)?.map(|(k, _)| k));
    }
    // A production focus closure has fixed frame and position inputs.
    // Reuse its measurements only during this pick. Movement replaces
    // the closure, even mid-pass. Arbitrary callbacks are always resampled.
    let fixed = sample(s, &mut rows, bias, &first)?
        && first.is_instance_of::<PyFunction>()
        && first
            .getattr("_late_fixed")
            .is_ok_and(|v| v.is(&PyBool::new(s.py(), true)));
    let best = core::pick(
        rows,
        far,
        |id, previous, (k, _)| {
            let focus = s.getattr(intern!(s.py(), "where"))?;
            if fixed && previous.is_finite() && focus.is(&first) {
                Ok(previous)
            } else {
                distance(&focus, k, id, bias)
            }
        },
        |(k, _)| {
            q.del_item(k)?;
            increment(&s.getattr("stats")?, "dropped")?;
            Ok(())
        },
        eligible,
    )?;
    Ok(best.map(|(k, _)| k))
}

#[pyfunction]
fn late_room(idle: &Obj<'_>) -> PyResult<bool> {
    if idle.is_none() {
        return Ok(true);
    }
    match idle.call0() {
        Err(e) if e.is_instance_of::<PyException>(idle.py()) => Ok(true),
        room => room?.is_truthy(),
    }
}

#[pyclass(frozen)]
struct LateResult {
    status: ResultKind,
    elapsed: f64,
}

/// Runs without the condition held. The caller reacquires it to commit.
#[pyfunction]
fn late_run(s: &Obj<'_>, k: &Obj<'_>, clock: &Obj<'_>) -> PyResult<LateResult> {
    let mut elapsed = 0.;
    let status = if !s.call_method1("ready", (k,))?.is_truthy()? {
        ResultKind::Waiting
    } else if s.call_method1("kept", (k,))?.is_truthy()? {
        ResultKind::Cached
    } else {
        let start = clock.call0()?.extract::<f64>()?;
        let ok = s.call_method1("build", (k,))?;
        elapsed = clock.call0()?.extract::<f64>()? - start;
        ResultKind::Built(if ok.is_none() {
            None
        } else {
            Some(ok.is_truthy()?)
        })
    };
    Ok(LateResult { status, elapsed })
}

#[pyfunction]
fn late_finish(
    s: &Obj<'_>,
    k: &Obj<'_>,
    tries: usize,
    settings: (usize, f64, f64),
    clock: &Obj<'_>,
    log: &Obj<'_>,
    result: Option<PyRef<'_, LateResult>>,
) -> PyResult<()> {
    let (limit, wait, retry) = settings;
    let (status, elapsed) = result.map_or((ResultKind::Built(Some(false)), 0.), |r| {
        (r.status, r.elapsed)
    });
    let stats = s.getattr("stats")?;
    let q = s.getattr("q")?.cast_into::<PyDict>()?;
    if matches!(status, ResultKind::Built(_)) {
        stats.set_item(
            "busy_s",
            stats.get_item("busy_s")?.extract::<f64>()? + elapsed,
        )?;
    }
    match core::finish(status, tries, limit, wait, retry) {
        Change::Wait(delay) => {
            if let Some(v) = q.get_item(k)? {
                v.set_item(1, clock.call0()?.extract::<f64>()? + delay)?;
            }
        }
        Change::Cached => {
            q.call_method1("pop", (k, s.py().None()))?;
            if tries == 0 {
                increment(&stats, "already")?;
            }
        }
        Change::Keep => {
            q.call_method1("pop", (k, s.py().None()))?;
            let kept = increment(&stats, "kept")?;
            log.call_method1(
                "info",
                (
                    "late work: %s built again and kept (%.1f s, try %d; %d kept, %d queued)",
                    late_name(k)?,
                    elapsed,
                    tries + 1,
                    kept,
                    q.len(),
                ),
            )?;
        }
        Change::GiveUp => {
            increment(&stats, "short")?;
            q.call_method1("pop", (k, s.py().None()))?;
            increment(&stats, "given_up")?;
            log.call_method1(
                "info",
                (
                    "late work: %s still short after %d builds: left to the next visit",
                    late_name(k)?,
                    tries + 1,
                ),
            )?;
        }
        Change::Retry(attempts, delay) => {
            increment(&stats, "short")?;
            if q.contains(k)? {
                q.set_item(
                    k,
                    entry(s.py(), attempts, clock.call0()?.extract::<f64>()? + delay)?,
                )?;
            }
        }
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LATE_WORK_ABI", 1)?;
    m.add_function(wrap_pyfunction!(late_name, m)?)?;
    m.add_function(wrap_pyfunction!(late_processes, m)?)?;
    m.add_function(wrap_pyfunction!(late_distance, m)?)?;
    m.add_function(wrap_pyfunction!(late_farthest, m)?)?;
    m.add_function(wrap_pyfunction!(late_note, m)?)?;
    m.add_function(wrap_pyfunction!(late_scan_due, m)?)?;
    m.add_function(wrap_pyfunction!(late_first, m)?)?;
    m.add_function(wrap_pyfunction!(late_ready, m)?)?;
    m.add_function(wrap_pyfunction!(late_pick, m)?)?;
    m.add_function(wrap_pyfunction!(late_room, m)?)?;
    m.add_function(wrap_pyfunction!(late_run, m)?)?;
    m.add_function(wrap_pyfunction!(late_finish, m)?)
}
