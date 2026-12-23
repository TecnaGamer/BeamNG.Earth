//! BeamMP helper scheduling. A hit in the store is checked again if a later
//! window overlaps it. Only unserved cells are deduplicated.
use pyo3::{exceptions::PyValueError, intern, prelude::*, types::*, IntoPyObjectExt};

type Obj<'py> = Bound<'py, PyAny>;
const METRES: f64 = 111320.0;

fn number(x: &Obj<'_>) -> bool {
    x.is_instance_of::<PyInt>() || x.is_instance_of::<PyFloat>()
}

fn players_with_code<'py>(players: &Obj<'py>, code: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    let py = players.py();
    let get = intern!(py, "get");
    let mut mine = Vec::new();
    for item in players.try_iter()? {
        let p = item?;
        if !p.is_instance_of::<PyDict>() {
            continue;
        }
        let codes = p.call_method1(get, (intern!(py, "codes"),))?;
        let plans = if codes.is_truthy()? {
            codes.call_method1(get, (intern!(py, "plans"),))?
        } else {
            py.None().into_bound(py)
        };
        if plans.eq(code)?
            && number(&p.call_method1(get, (intern!(py, "lat"),))?)
            && number(&p.call_method1(get, (intern!(py, "lon"),))?)
        {
            mine.push(p);
        }
    }
    Ok(mine)
}

fn scale<'py>(cx: &Bound<'py, PyModule>, lat: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let rad = cx.getattr("math")?.call_method1("radians", (lat,))?;
    let c = cx.getattr("dmath")?.call_method1("cos", (rad,))?;
    let floor = PyFloat::new(py, 0.01);
    PyFloat::new(py, METRES)
        .as_any()
        .mul(if floor.gt(&c)? { floor.into_any() } else { c })
}

fn ahead<'py>(
    cx: &Bound<'py, PyModule>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    h: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    let d = cx.getattr("AHEAD_V")?.mul(cx.getattr("AHEAD_S")?)?;
    let heading = || cx.getattr("math")?.call_method1("radians", (h,));
    let y = lat.add(
        d.mul(cx.getattr("dmath")?.call_method1("cos", (heading()?,))?)?
            .div(METRES)?,
    )?;
    let x = lon.add(
        d.mul(cx.getattr("dmath")?.call_method1("sin", (heading()?,))?)?
            .div(scale(cx, lat)?)?,
    )?;
    Ok((y, x, cx.getattr("RADIUS_M")?.mul(0.6)?))
}

fn distance<'py>(
    cx: &Bound<'py, PyModule>,
    mine: &[Obj<'py>],
    center: Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let y = center.get_item(0)?;
    let x = center.get_item(1)?;
    let lat_key = intern!(py, "lat");
    let lon_key = intern!(py, "lon");
    let mut best = None;
    for p in mine {
        // Re-read both coordinates after each callback. Moving a player
        // while enumerating cells must affect the next distance calculation.
        let lat = p.get_item(lat_key)?;
        let score = if let (Ok(y), Ok(x), Ok(la), true) = (
            y.cast_exact::<PyFloat>(),
            x.cast_exact::<PyFloat>(),
            lat.cast_exact::<PyFloat>(),
            p.is_exact_instance_of::<PyDict>(),
        ) {
            let lon = p.get_item(lon_key)?;
            if let Ok(lo) = lon.cast_exact::<PyFloat>() {
                let dy = (y.value() - la.value()) * METRES;
                let dx = (x.value() - lo.value()) * METRES * libm::cos(la.value().to_radians());
                crate::py_hypot(dy, dx)
            } else {
                host_distance(cx, p, y.as_any(), x.as_any(), lat, Some(lon))?
            }
        } else {
            host_distance(cx, p, &y, &x, lat, None)?
        };
        if best.is_none_or(|d| score < d) {
            best = Some(score);
        }
    }
    best.ok_or_else(|| PyValueError::new_err("min() arg is an empty sequence"))?
        .into_bound_py_any(py)
}

// Preserve host numeric protocols and access order for non-JSON scalars,
// large integers, and custom mappings returned by callers.
fn host_distance<'py>(
    cx: &Bound<'py, PyModule>,
    p: &Obj<'py>,
    y: &Obj<'py>,
    x: &Obj<'py>,
    lat: Obj<'py>,
    lon: Option<Obj<'py>>,
) -> PyResult<f64> {
    let py = cx.py();
    let dy = y.sub(lat)?.mul(METRES)?;
    let lon = match lon {
        Some(value) => value,
        None => p.get_item(intern!(py, "lon"))?,
    };
    let dx = x.sub(lon)?.mul(METRES)?;
    let rad = cx
        .getattr("math")?
        .call_method1("radians", (p.get_item(intern!(py, "lat"))?,))?;
    let cos = cx.getattr("dmath")?.call_method1("cos", (rad,))?;
    cx.getattr("math")?
        .call_method1("hypot", (dy, dx.mul(cos)?))?
        .extract()
}

fn requested<'py>(
    m: &Obj<'py>,
    code: &Obj<'py>,
    sig: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let py = m.py();
    if !m.is_instance_of::<PyDict>()
        || !m.call_method1("get", ("c",))?.eq(code)?
        || !m
            .call_method1("get", ("key",))?
            .is_instance_of::<PyString>()
    {
        return Ok(None);
    }
    let parts = m.get_item("key")?.call_method1("split", ("/",))?;
    if parts.len()? != 3 || !parts.get_item(0)?.eq("plans")? || !parts.get_item(1)?.eq(sig)? {
        return Ok(None);
    }
    // Miss keys accept str forms understood by int(), including whitespace,
    // signs and non-ASCII digits. A malformed component only drops this miss.
    let parse = || -> PyResult<_> {
        let mut values = Vec::with_capacity(3);
        let int = py.get_type::<PyInt>();
        for part in parts
            .get_item(2)?
            .call_method1("split", ("_",))?
            .try_iter()?
        {
            values.push(int.call1((part?,))?);
        }
        Ok(values)
    };
    match parse() {
        Ok(v) if v.len() == 3 => Ok(Some(PyTuple::new(py, v)?)),
        Ok(_) => Ok(None),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn sh_wanted_cells<'py>(
    cx: &Bound<'py, PyModule>,
    players: &Obj<'py>,
    misses: &Obj<'py>,
    code: &Obj<'py>,
    have: &Obj<'py>,
    sig: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let grid = py.import("mapcells")?;
    let mine = players_with_code(players, code)?;
    let result = PyList::empty(py);
    if mine.is_empty() {
        return Ok(result);
    }
    let out = PyDict::new(py);
    let needed = |cell: &Bound<'py, PyTuple>| -> PyResult<bool> {
        Ok(!out.contains(cell)? && !have.call1((cell,))?.is_truthy()?)
    };
    let kwargs = PyDict::new(py);
    kwargs.set_item("max_cells", 800)?;
    for p in &mine {
        let y = p.get_item(intern!(py, "lat"))?;
        let x = p.get_item(intern!(py, "lon"))?;
        let radius = cx.getattr("RADIUS_M")?;
        let heading = p.call_method1("get", ("h",))?;
        let forward = if number(&heading) {
            Some(ahead(cx, &y, &x, &heading)?)
        } else {
            None
        };
        for (lat, lon, r) in std::iter::once((y, x, radius)).chain(forward) {
            let dy = r.div(METRES)?;
            let dx = r.div(scale(cx, &lat)?)?;
            let bbox = (lat.sub(&dy)?, lon.sub(&dx)?, lat.add(dy)?, lon.add(dx)?);
            let keys = grid.call_method("cells_for_bbox", bbox, Some(&kwargs))?;
            for item in keys.try_iter()? {
                let k = item?;
                let cell = PyTuple::new(
                    py,
                    [
                        k.getattr(intern!(py, "z"))?,
                        k.getattr(intern!(py, "x"))?,
                        k.getattr(intern!(py, "y"))?,
                    ],
                )?;
                if needed(&cell)? {
                    let d = distance(cx, &mine, k.call_method0(intern!(py, "center"))?)?;
                    out.set_item(cell, d)?;
                }
            }
        }
    }
    // A requested cell outside all windows gets priority. A prior window
    // entry keeps its original score even when a miss names the same cell.
    if misses.is_truthy()? {
        for m in misses.try_iter()? {
            if let Some(cell) = requested(&m?, code, sig)? {
                if needed(&cell)? {
                    let key = grid.getattr("CellKey")?.call1(&cell)?;
                    let d = distance(cx, &mine, key.call_method0("center")?)?;
                    out.set_item(cell, d.mul(0.5)?)?;
                }
            }
        }
    }
    for (cell, d) in out.iter() {
        result.append((d, cell))?;
    }
    result.sort()?;
    Ok(result)
}
