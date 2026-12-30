//! Disk-only lookups for the place details API.
use pyo3::{exceptions::*, intern, prelude::*, types::*, IntoPyObjectExt};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn pd_tile_on_disk<'py>(
    pmtiles: &Obj<'py>,
    archive: &Obj<'py>,
    z: &Obj<'py>,
    x: &Obj<'py>,
    y: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = archive.py();
    let reader = archive.getattr(intern!(py, "r"))?;
    let got = reader
        .getattr(intern!(py, "mem_get"))?
        .call1(((archive.getattr(intern!(py, "theme"))?, (z, x, y)),))?;
    if !got.is_none() {
        return Ok(got);
    }
    let read = pmtiles.getattr(intern!(py, "_read"))?;
    read.call1((archive.call_method1(intern!(py, "_tile_path"), (z, x, y))?,))
}

#[pyfunction]
fn pd_lookup_init<'py>(
    ctx: &Obj<'py>,
    lookup: &Obj<'py>,
    reader: &Obj<'py>,
    kept: &Obj<'py>,
    release: &Obj<'py>,
    constant: &Obj<'py>,
) -> PyResult<()> {
    lookup.setattr("tile_bytes", reader)?;
    lookup.setattr("kept", kept)?;
    lookup.setattr(
        "_release",
        if release.is_callable() {
            release
        } else {
            constant
        },
    )?;
    lookup.setattr("_tiles", ctx.call_method0("OrderedDict")?)?;
    lookup.setattr("_lock", ctx.getattr("threading")?.call_method0("Lock")?)
}

// The same lock protects lookup, recency changes and eviction, never the I/O or decoder.
fn locked<T>(lookup: &Obj<'_>, action: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    let py = lookup.py();
    let lock = lookup.getattr(intern!(py, "_lock"))?;
    lock.call_method0(intern!(py, "__enter__"))?;
    let result = action();
    match &result {
        Ok(_) => {
            lock.call_method1(intern!(py, "__exit__"), (py.None(), py.None(), py.None()))?;
        }
        Err(e) => {
            lock.call_method1(
                intern!(py, "__exit__"),
                (e.get_type(py), e.value(py), e.traceback(py)),
            )?;
        }
    }
    result
}
#[pyfunction]
fn pd_lookup_tile<'py>(ctx: &Obj<'py>, lookup: &Obj<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = lookup.py();
    let release = lookup.call_method0(intern!(py, "_release"))?;
    let rel = if release.is_truthy()? {
        release.str()?
    } else {
        intern!(py, "").clone()
    };
    let coords = py.get_type::<PyTuple>().call1((key,))?;
    let full = (&rel,).into_bound_py_any(py)?.add(&coords)?;
    let hit = locked(lookup, || {
        let old = lookup.getattr_opt(intern!(py, "_rel"))?;
        let tiles = lookup.getattr(intern!(py, "_tiles"))?;
        if rel.as_any().ne(old.as_ref().unwrap_or(rel.as_any()))? {
            tiles.call_method0(intern!(py, "clear"))?;
        }
        lookup.setattr(intern!(py, "_rel"), &rel)?;
        let got = tiles.call_method1(intern!(py, "get"), (&full,))?;
        if !got.is_none() {
            tiles.call_method1(intern!(py, "move_to_end"), (&full,))?;
        }
        Ok(got)
    })?;
    if !hit.is_none() {
        return Ok(hit);
    }
    let raw = lookup.call_method1(intern!(py, "tile_bytes"), coords.cast::<PyTuple>()?)?;
    if raw.is_none() {
        return Ok(raw);
    }
    let got = match ctx.call_method1(intern!(py, "decode_tile"), (raw,)) {
        Ok(v) => v,
        Err(e) => {
            if !(e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyEOFError>(py)
                || e.is_instance(py, &ctx.getattr("struct")?.getattr("error")?)
                || e.is_instance(py, &ctx.getattr("zlib")?.getattr("error")?))
            {
                return Err(e);
            }
            let message =
                intern!(py, "place tile {}: {}").call_method1("format", (&full, e.value(py)))?;
            let failure = PyErr::from_value(py.get_type::<PyLookupError>().call1((message,))?);
            failure.set_context(py, Some(e.clone_ref(py)));
            failure.set_cause(py, Some(e));
            return Err(failure);
        }
    };
    locked(lookup, || {
        let tiles = lookup.getattr(intern!(py, "_tiles"))?;
        tiles.set_item(&full, &got)?;
        while tiles
            .len()?
            .into_bound_py_any(py)?
            .gt(lookup.getattr(intern!(py, "kept"))?)?
        {
            let kwargs = PyDict::new(py);
            kwargs.set_item("last", false)?;
            tiles.call_method("popitem", (), Some(&kwargs))?;
        }
        Ok(())
    })?;
    Ok(got)
}
#[pyfunction]
fn pd_lookup_tags<'py>(lookup: &Obj<'py>, key: &Obj<'py>, pid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = lookup.py();
    match lookup.call_method1(intern!(py, "_tile"), (key,)) {
        Ok(tile) if tile.is_truthy()? => tile.call_method1(intern!(py, "get"), (pid,)),
        Ok(_) => Ok(py.None().into_bound(py)),
        Err(e) if e.is_instance_of::<PyLookupError>(py) => Ok(py.None().into_bound(py)),
        Err(e) => Err(e),
    }
}

fn cell<'py>(map: &Obj<'py>, lat: &Obj<'py>, lon: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = map.py();
    let c = map.call_method1(intern!(py, "cell_of"), (lat, lon))?;
    (
        c.getattr(intern!(py, "z"))?,
        c.getattr(intern!(py, "x"))?,
        c.getattr(intern!(py, "y"))?,
    )
        .into_bound_py_any(py)
}
#[pyfunction]
fn pd_near_cells<'py>(
    map: &Obj<'py>,
    edge: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    own: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = map.py();
    let near = PySet::empty(py)?;
    let minus = edge.neg()?;
    for dy in [&minus, edge] {
        let la = lat.add(dy)?;
        if la.abs()?.gt(map.getattr(intern!(py, "MAX_LAT"))?)? {
            continue;
        }
        for dx in [&minus, edge] {
            let mut lo = lon.add(dx)?;
            if lo.gt(180.0)? {
                lo = lo.sub(360.0)?;
            } else if lo.lt(-180.0)? {
                lo = lo.add(360.0)?;
            }
            let key = cell(map, &la, &lo)?;
            if key.ne(own)? {
                near.add(key)?;
            }
        }
    }
    let sorted = PyList::new(py, near.iter())?;
    sorted.sort()?;
    Ok(sorted)
}

fn triplet<'py>(row: Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    if row.is_exact_instance_of::<PyTuple>() && row.len()? == 3 {
        return row.extract();
    }
    let py = row.py();
    let mut it = match row.try_iter() {
        Err(e) if e.is_instance_of::<PyTypeError>(py) && !row.get_type().hasattr("__iter__")? => {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                row.get_type().name()?
            )))
        }
        r => r?,
    };
    let mut take = |i: usize| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 3, got {i})"))
        })
    };
    let parts = (take(0)?, take(1)?, take(2)?);
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        ));
    }
    Ok(parts)
}

#[pyfunction]
fn pd_lookup_find<'py>(
    ctx: &Obj<'py>,
    lookup: &Obj<'py>,
    wanted: &Obj<'py>,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyList>)> {
    let py = lookup.py();
    let found = PyList::empty(py);
    let missing = PyList::empty(py);
    for row in wanted.try_iter()? {
        let (pid, lat, lon) = triplet(row?)?;
        let own = cell(&ctx.getattr(intern!(py, "mapcells"))?, &lat, &lon)?;
        let mut tags = lookup.call_method1(intern!(py, "_tags"), (&own, &pid))?;
        if tags.is_none() {
            let near = ctx.call_method1(intern!(py, "_near_cells"), (lat, lon, own))?;
            for key in near.try_iter()? {
                tags = lookup.call_method1(intern!(py, "_tags"), (key?, &pid))?;
                if !tags.is_none() {
                    break;
                }
            }
        }
        if tags.is_none() {
            missing.append(pid)?;
        } else {
            found.append(ctx.call_method1(intern!(py, "details"), (tags,))?)?;
        }
    }
    Ok((found, missing))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pd_tile_on_disk, m)?)?;
    m.add_function(wrap_pyfunction!(pd_lookup_init, m)?)?;
    m.add_function(wrap_pyfunction!(pd_lookup_tile, m)?)?;
    m.add_function(wrap_pyfunction!(pd_lookup_tags, m)?)?;
    m.add_function(wrap_pyfunction!(pd_lookup_find, m)?)?;
    m.add_function(wrap_pyfunction!(pd_near_cells, m)?)?;
    Ok(())
}
