//! BeamMP's worker callbacks. Resolve tag releases before the grader forms a cache key.
//! Keep the same NumPy grid as the online planner, including the nine-point walk order.
use pyo3::{
    exceptions::{PyAttributeError, PyException, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::PyTuple,
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn optional<'py>(obj: &Obj<'py>, key: &Bound<'py, pyo3::types::PyString>) -> PyResult<Obj<'py>> {
    match obj.getattr(key) {
        Err(e) if e.is_instance_of::<PyAttributeError>(obj.py()) => {
            Ok(obj.py().None().into_bound(obj.py()))
        }
        r => r,
    }
}

#[pyfunction]
pub(super) fn sh_init_worker<'py>(cx: &Ctx<'py>, cache: &Obj<'py>) -> PyResult<()> {
    let py = cx.py();
    let bw = py.import(intern!(py, "blockworker"))?;
    py.import(intern!(py, "earthd"))?
        .call_method0(intern!(py, "raise_open_files"))?;
    let init = bw.getattr(intern!(py, "init"))?;
    let yes = true.into_bound_py_any(py)?;
    let no = false.into_bound_py_any(py)?;
    let none = py.None().into_bound(py);
    let args = PyTuple::new(
        py,
        [
            cache.clone(),
            no.clone(),
            yes.clone(),
            yes.clone(),
            yes.clone(),
            yes.clone(),
            none.clone(),
            cx.getattr(intern!(py, "logging"))?
                .getattr(intern!(py, "WARNING"))?,
            bw.getattr(intern!(py, "AIRPORTS_POINTER"))?,
            yes,
            0.into_bound_py_any(py)?,
            none,
            no,
        ],
    )?;
    init.call1(args)?;
    cx.getattr(intern!(py, "_w"))?
        .set_item(intern!(py, "bw"), bw)?;
    cx.call_method0(intern!(py, "_warm_versions"))?;
    Ok(())
}

#[pyfunction]
pub(super) fn sh_warm_versions(cx: &Ctx<'_>) -> PyResult<()> {
    let py = cx.py();
    let state = cx
        .getattr(intern!(py, "_w"))?
        .get_item(intern!(py, "bw"))?
        .getattr(intern!(py, "_s"))?;
    let md = optional(&state, intern!(py, "md"))?;
    // Resolve both references first, even if a version() call replaces a source.
    let sources = [
        optional(&md, intern!(py, "rail_tags"))?,
        optional(&md, intern!(py, "lane_tags"))?,
    ];
    for source in sources {
        if !source.is_none() && source.hasattr(intern!(py, "version"))? {
            if let Err(e) = source.call_method0(intern!(py, "version")) {
                if !e.is_instance_of::<PyException>(py) {
                    return Err(e);
                }
                cx.call_method1(
                    "_sh_worker_report",
                    (
                        e.value(py),
                        "info",
                        ("helper: %s version: %s: %s", source.get_type().name()?),
                    ),
                )?;
            }
        }
    }
    let roads = py.import(intern!(py, "roadz"))?;
    if roads.getattr(intern!(py, "ON"))?.is_truthy()?
        && roads.getattr(intern!(py, "DE_ON"))?.is_truthy()?
    {
        if let Err(e) = py
            .import(intern!(py, "dedom"))
            .and_then(|m| m.call_method0(intern!(py, "identity")))
        {
            if !e.is_instance_of::<PyException>(py) {
                return Err(e);
            }
            cx.call_method1(
                "_sh_worker_report",
                (e.value(py), "info", ("helper: dedecks: %s: %s",)),
            )?;
        }
    }
    Ok(())
}

// Use existing tuples directly. A callback may also return a list or a lazy
// iterable. Read only one extra entry before reporting an unpacking error.
fn unpack(value: Obj<'_>, n: usize) -> PyResult<Bound<'_, PyTuple>> {
    let py = value.py();
    if let Ok(t) = value.cast_exact::<PyTuple>() {
        if t.len() == n {
            return Ok(t.clone());
        }
    }
    let mut it = match value.try_iter() {
        Err(e)
            if e.is_instance_of::<PyTypeError>(py)
                && !value.get_type().hasattr(intern!(py, "__iter__"))?
                && !value.get_type().hasattr(intern!(py, "__getitem__"))? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                value.get_type().name()?
            )))
        }
        other => other?,
    };
    let mut fields = Vec::with_capacity(n);
    for i in 0..n {
        fields.push(it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {n}, got {i})"
            ))
        })?)
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {n})"
        )));
    }
    PyTuple::new(py, fields)
}

#[pyfunction]
pub(super) fn sh_expect<'py>(cx: &Ctx<'py>, lat: &Obj<'py>, lon: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    cx.call_method0(intern!(py, "_warm_versions"))?;
    let state = cx
        .getattr(intern!(py, "_w"))?
        .get_item(intern!(py, "bw"))?
        .getattr(intern!(py, "_s"))?;
    let anchor = unpack(state.call_method1(intern!(py, "anchor"), (1, lat, lon))?, 2)?;
    let grader = anchor.get_item(0)?;
    let pc = optional(&grader, intern!(py, "shared"))?;
    if pc.is_none() || pc.getattr(intern!(py, "persist"))?.is_none() {
        return Ok(py.None().into_bound(py));
    }
    // Revisit keys include repr(versions). Preserve the original nested objects.
    let sig = pc.getattr(intern!(py, "signature"))?;
    let versions = pc
        .getattr(intern!(py, "persist"))?
        .get_item(1)?
        .get_item(2)?;
    (sig, versions).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn sh_plan<'py>(cx: &Ctx<'py>, args: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let cell = unpack(args.clone(), 3)?;
    let np = py.import(intern!(py, "numpy"))?;
    let cells = py.import(intern!(py, "mapcells"))?;
    let bw = cx.getattr(intern!(py, "_w"))?.get_item(intern!(py, "bw"))?;
    let clock = || {
        cx.getattr(intern!(py, "time"))?
            .call_method0(intern!(py, "perf_counter"))
    };
    let start = clock()?;
    let key = || -> PyResult<_> { Ok((cell.get_item(0)?, cell.get_item(1)?, cell.get_item(2)?)) };
    let plan = || -> PyResult<Obj<'py>> {
        let k = cells.call_method1(intern!(py, "CellKey"), &cell)?;
        let bounds = unpack(k.call_method0(intern!(py, "bounds"))?, 4)?;
        let center = unpack(k.call_method0(intern!(py, "center"))?, 2)?;
        let anchor = unpack(
            bw.getattr(intern!(py, "_s"))?.call_method1(
                intern!(py, "anchor"),
                (1, center.get_item(0)?, center.get_item(1)?),
            )?,
            2,
        )?;
        let mesh = np.getattr(intern!(py, "meshgrid"))?;
        let lat = np.call_method1(
            intern!(py, "linspace"),
            (bounds.get_item(1)?, bounds.get_item(3)?, 3),
        )?;
        let lon = np.call_method1(
            intern!(py, "linspace"),
            (bounds.get_item(0)?, bounds.get_item(2)?, 3),
        )?;
        let grids = unpack(mesh.call1((lat, lon))?, 2)?;
        let prepare = anchor.get_item(0)?.getattr(intern!(py, "prepare"))?;
        prepare.call1((
            grids.get_item(0)?.call_method0(intern!(py, "ravel"))?,
            grids.get_item(1)?.call_method0(intern!(py, "ravel"))?,
        ))?;
        (key()?, clock()?.sub(&start)?, true).into_bound_py_any(py)
    };
    match plan() {
        Err(e) if e.is_instance_of::<PyException>(py) => {
            let elapsed = cx.call_method1(
                "_sh_worker_report",
                (
                    e.value(py),
                    "warning",
                    ("helper: cell %s: %s: %s", key()?),
                    &start,
                ),
            )?;
            (key()?, elapsed, false).into_bound_py_any(py)
        }
        other => other,
    }
}
