//! Atlas coordinates and the wear fields of the road tile revisit key.
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyString, PyTuple},
    IntoPyObjectExt,
};
type Obj<'p> = Bound<'p, PyAny>;
type Ctx<'p> = Bound<'p, PyModule>;

#[pyfunction]
pub(super) fn rw_grid<'p>(cx: &Ctx<'p>, cols: &Obj<'p>, rows: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = cx.py();
    if cols.is_exact_instance_of::<PyInt>() && rows.is_exact_instance_of::<PyInt>() {
        if let (Ok(w), Ok(h)) = (cols.extract::<i32>(), rows.extract::<i32>()) {
            if w <= 0 || h <= 0 {
                return Ok(PyTuple::empty(py).into_any());
            }
            // No speculative reservation for user-supplied dimensions.
            let mut cells = Vec::new();
            for r in 0..h {
                let v = 1.0 - f64::from(r) / f64::from(h);
                for c in 0..w {
                    cells.push((
                        f64::from(c) / f64::from(w),
                        v - 1.0 / f64::from(h),
                        f64::from(c + 1) / f64::from(w),
                        v,
                    ));
                }
            }
            return Ok(PyTuple::new(py, cells)?.into_any());
        }
    }
    // Nonstandard index types can override division and yield NumPy scalars.
    let range = PyModule::import(py, "builtins")?.getattr("range")?;
    let one = PyFloat::new(py, 1.);
    let mut cells = Vec::new();
    for r in range.call1((rows,))?.try_iter()? {
        let r = r?;
        for c in range.call1((cols,))?.try_iter()? {
            let c = c?;
            let v = one.sub(r.div(rows)?)?;
            cells.push((
                c.div(cols)?,
                v.sub(one.div(rows)?)?,
                c.add(1)?.div(cols)?,
                v,
            ));
        }
    }
    Ok(PyTuple::new(py, cells)?.into_any())
}

// The lower right quarter of the manhole sheet holds four smaller covers.
#[pyfunction]
pub(super) fn rw_small<'p>(
    py: Python<'p>,
    cells: Vec<(f64, f64, f64, f64)>,
) -> PyResult<Bound<'p, PyTuple>> {
    PyTuple::new(
        py,
        cells
            .into_iter()
            .map(|(x, y, u, v)| (0.5 + x / 2., y / 2., 0.5 + u / 2., v / 2.)),
    )
}

#[pyfunction]
pub(super) fn rw_tier_of<'p>(cx: &Ctx<'p>, setting: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = cx.py();
    let env = cx.getattr(intern!(py, "ENV_TIER"))?;
    if !env.is_none() {
        return Ok(env);
    }
    let value = if setting.is_instance(&py.get_type::<PyDict>())? {
        setting.call_method1(intern!(py, "get"), (intern!(py, "tier"),))?
    } else {
        setting.clone()
    };
    let default = || cx.getattr(intern!(py, "DEFAULT_TIER"));
    if value.is_none() {
        return default();
    }
    if value.is_instance(&py.get_type::<PyString>())? {
        let tiers = cx.getattr(intern!(py, "TIERS"))?;
        let key = value
            .call_method0(intern!(py, "strip"))?
            .call_method0(intern!(py, "lower"))?;
        return tiers.call_method1(intern!(py, "get"), (key, default()?));
    }
    let as_int = py.get_type::<PyInt>();
    let numeric = || -> PyResult<Obj<'p>> {
        let n = as_int.call1((value,))?;
        if let Ok(i) = n.extract::<i64>() {
            return i.clamp(0, 2).into_bound_py_any(py);
        }
        // For arbitrary precision Python integers, use the host's dtype rules.
        let clipped = cx
            .getattr(intern!(py, "np"))?
            .call_method1(intern!(py, "clip"), (n, 0, 2))?;
        as_int.call1((clipped,))
    };
    match numeric() {
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            default()
        }
        res => res,
    }
}

#[pyfunction]
pub(super) fn rw_fall_of<'p>(cx: &Ctx<'p>, wear: &Obj<'p>, lat: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = cx.py();
    if !wear.is_instance(&py.get_type::<PyDict>())? {
        return 0.0f64.into_bound_py_any(py);
    }
    let off = intern!(py, "off");
    let mode = wear.call_method1(intern!(py, "get"), (intern!(py, "season"), off))?;
    if mode.is_none()
        || py.None().bind(py).eq(&mode)?
        || off.as_any().eq(&mode)?
        || intern!(py, "summer").as_any().eq(&mode)?
    {
        return 0.0f64.into_bound_py_any(py);
    }
    let season = PyModule::import(py, intern!(py, "season"))?;
    let float = py.get_type::<PyFloat>();
    let a = season.call_method1(intern!(py, "amounts_for"), (mode, float.call1((lat,))?))?;
    let fall = float.call1((a.get_item(intern!(py, "fall"))?,))?;
    let weight = cx.getattr(intern!(py, "WINTER_LEAVES"))?;
    let winter = weight.mul(float.call1((a.get_item(intern!(py, "winter"))?,))?)?;
    let f = if winter.gt(&fall)? { winter } else { fall };
    let step = intern!(py, "FALL_STEP");
    let q = f.div(cx.getattr(step)?)?;
    let rounded =
        PyModule::import(py, intern!(py, "builtins"))?.call_method1(intern!(py, "round"), (q,))?;
    rounded.mul(cx.getattr(step)?)
}

#[pyfunction]
pub(super) fn rw_wear_key<'p>(cx: &Ctx<'p>, wear: &Obj<'p>, lat: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = cx.py();
    let tier = cx.call_method1(intern!(py, "tier_of"), (wear,))?;
    let fall = if tier.ge(2)? {
        cx.call_method1(intern!(py, "fall_of"), (wear, lat))?
    } else {
        0.0f64.into_bound_py_any(py)?
    };
    (tier, fall).into_bound_py_any(py)
}
