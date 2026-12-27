//! Select Layercake row groups and dispatch the existing row and road-column kernels.
use pyo3::{
    exceptions::{PyKeyError, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::*,
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn ot_way_id<'py>(cx: &Module<'py>, record: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    // Fast path for ordinary Overture source records. The full decimal
    // protocol also accepts non-ASCII digits and arbitrary size integers.
    if let Ok(v) = record.cast_exact::<PyString>() {
        if let Ok(s) = v.to_str() {
            if !s.starts_with('w') {
                return Ok(py.None().into_bound(py));
            }
            let rest = &s[1..];
            let n = rest.bytes().take_while(u8::is_ascii_digit).count();
            if rest.as_bytes().get(n).is_none_or(u8::is_ascii) {
                if n == 0 {
                    return Ok(py.None().into_bound(py));
                }
                if n <= 19 {
                    if let Ok(id) = rest[..n].parse::<u64>() {
                        return id.into_bound_py_any(py);
                    }
                }
                return py.get_type::<PyInt>().call1((&rest[..n],));
            }
        }
    }
    if !record.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    let m = cx
        .getattr(intern!(py, "re"))?
        .call_method1(intern!(py, "match"), (r"^w(\d+)", record))?;
    if !m.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    py.get_type::<PyInt>()
        .call1((m.call_method1(intern!(py, "group"), (1,))?,))
}

// Python reports a value that is neither iterable nor a sequence as "cannot
// unpack non-iterable T object", with T the type's C name (numpy.float64, not
// float64). iter() quotes that name in its own message.
fn not_iterable(value: &Obj<'_>, err: PyErr) -> PyResult<PyErr> {
    if value.get_type().hasattr("__iter__")? {
        return Ok(err);
    }
    let text = err.value(value.py()).str()?;
    let name = text
        .to_str()?
        .strip_prefix('\'')
        .and_then(|v| v.strip_suffix("' object is not iterable"));
    Ok(match name {
        Some(name) => PyTypeError::new_err(format!("cannot unpack non-iterable {name} object")),
        None => err,
    })
}

pub(super) fn unpack<'py, const N: usize>(value: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let mut iter = match value.try_iter() {
        Err(err) if err.is_instance_of::<PyTypeError>(value.py()) => {
            return Err(not_iterable(value, err)?);
        }
        result => result?,
    };
    let mut out = Vec::with_capacity(N);
    for i in 0..N {
        out.push(iter.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {i})"
            ))
        })?);
    }
    if iter.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(out.try_into().unwrap())
}

fn stat<'py>(
    group: &Obj<'py>,
    key: &Bound<'py, PyString>,
    index: usize,
    default: f64,
) -> PyResult<Bound<'py, PyFloat>> {
    let py = group.py();
    let result: PyResult<Bound<'py, PyFloat>> = (|| {
        let v = group
            .get_item(intern!(py, "bbox"))?
            .get_item(key)?
            .get_item(index)?;
        if let Ok(f) = v.cast_exact::<PyFloat>() {
            return Ok(f.clone());
        }
        py.get_type::<PyFloat>()
            .call1((v,))?
            .cast_into::<PyFloat>()
            .map_err(Into::into)
    })();
    match result {
        Err(e)
            if e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            Ok(PyFloat::new(py, default))
        }
        value => value,
    }
}

#[pyfunction]
pub(super) fn ot_candidates<'py>(
    _cx: &Module<'py>,
    groups: &Obj<'py>,
    bounds: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = groups.py();
    let [west, south, east, north] = unpack(bounds)?;
    let pairs = py
        .import("builtins")?
        .call_method1("sorted", (groups.call_method0("items")?,))?;
    let selected = PyList::empty(py);
    for pair in pairs.try_iter()? {
        let pair = pair?;
        let (id, g) =
            if let Some(tuple) = pair.cast_exact::<PyTuple>().ok().filter(|t| t.len() == 2) {
                (tuple.get_item(0)?, tuple.get_item(1)?)
            } else {
                let [id, g] = unpack(&pair)?;
                (id, g)
            };
        if stat(&g, intern!(py, "xmin"), 0, -1e9)?.le(&east)?
            && stat(&g, intern!(py, "xmax"), 1, 1e9)?.ge(&west)?
            && stat(&g, intern!(py, "ymin"), 0, -1e9)?.le(&north)?
            && stat(&g, intern!(py, "ymax"), 1, 1e9)?.ge(&south)?
        {
            selected.append(id)?;
        }
    }
    Ok(selected)
}

fn columns<'py>(cx: &Module<'py>) -> PyResult<Obj<'py>> {
    cx.py()
        .get_type::<PyList>()
        .call1((cx.getattr("COLUMNS")?,))
}

#[pyfunction]
pub(super) fn ot_rows<'py>(cx: &Module<'py>, t: &Obj<'py>, idx: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let np = cx.getattr("np")?;
    let indices = if idx.is_instance(&np.getattr("ndarray")?)? {
        idx.clone()
    } else {
        let fail = || {
            PyTypeError::new_err(
                "osmtags._rows: idx is an int64 array or a list / tuple of ints (the contract)",
            )
        };
        if !idx.is_exact_instance_of::<PyList>() && !idx.is_exact_instance_of::<PyTuple>() {
            return Err(fail());
        }
        for i in idx.try_iter()? {
            if !i?.is_exact_instance_of::<PyInt>() {
                return Err(fail());
            }
        }
        np.call_method1("array", (idx, np.getattr("int64")?))?
    };
    let sorted = py.import("builtins")?.getattr("sorted")?;
    cx.getattr("_ot_api")?.call_method1(
        "osm_rows",
        (
            t,
            indices,
            columns(cx)?,
            sorted.call1((cx.getattr("TEXT_COLUMNS")?,))?,
            sorted.call1((cx.getattr("INT_COLUMNS")?,))?,
        ),
    )
}

#[pyfunction]
pub(super) fn ot_tags_of<'py>(cx: &Module<'py>, rows: &Obj<'py>) -> PyResult<Obj<'py>> {
    let values = if rows.is_exact_instance_of::<PyList>() {
        rows.clone()
    } else {
        cx.py().get_type::<PyList>().call1((rows,))?
    };
    cx.getattr("_ot_api")?
        .call_method1("osm_tags", (values, columns(cx)?))
}

/// tags[way]'s lit value, "" without the way or the tag.
fn lit<'py>(tags: &Obj<'py>, way: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = tags.py();
    let row = tags.call_method1(intern!(py, "get"), (way, PyDict::new(py)))?;
    row.call_method1(intern!(py, "get"), (intern!(py, "lit"), intern!(py, "")))
}

/// With standalone paths on (standalonepaths.enabled), the lit tag of each walking path in attrs "osm_way_lit", and in
/// the rule table "osm_lighting" the lit ranges of the paths made of several ways. Road cells store source IDs; direct
/// lighting is resolved at decode with the current OSM tags.
fn path_lighting<'py>(
    cx: &Module<'py>,
    mg: &Module<'py>,
    feats: &Obj<'py>,
    tags: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<()> {
    let py = cx.py();
    let attrs = feats.getattr("attrs")?;
    if !py.import("standalonepaths")?.call_method0("enabled")?.is_truthy()? || !attrs.contains("class")? {
        return Ok(());
    }
    let widths = py.get_type::<PyList>().call1((py.import("pathlayout")?.getattr("WIDTH")?,))?;
    let mask = cx.getattr("np")?.call_method1("isin", (attrs.get_item("class")?, widths))?;
    let mask: Vec<bool> = mask.call_method0("tolist")?.extract()?;
    if !mask.contains(&true) {
        return Ok(());
    }
    let values = PyList::empty(py);
    for (way, path) in ids.try_iter()?.zip(&mask) {
        values.append(if *path { lit(tags, &way?)? } else { intern!(py, "").clone().into_any() })?;
    }
    attrs.set_item("osm_way_lit", mg.call_method1("text_column", (values,))?)?;
    let rules = feats.getattr("rules")?;
    let sources = rules.call_method1("get", ("src_ways",))?;
    if sources.is_none() {
        return Ok(());
    }
    let column = |name: &str| sources.getattr(name)?.try_iter();
    let (feature, value, start, end) = (column("feature")?, column("value")?, column("start")?, column("end")?);
    let spans = PyList::empty(py);
    for (((i, record), start), end) in feature.zip(value).zip(start).zip(end) {
        let i = i?;
        if *mask
            .get(i.extract::<usize>()?)
            .ok_or_else(|| PyValueError::new_err("src_ways names a feature that is not there"))?
        {
            let way = ot_way_id(cx, record?.str()?.as_any())?;
            spans.append((i, lit(tags, &way)?.str()?, (start?, end?)))?;
        }
    }
    rules.set_item("osm_lighting", mg.call_method1("rule_table", (spans,))?)?;
    Ok(())
}

#[pyfunction]
pub(super) fn ot_join<'py>(
    cx: &Module<'py>,
    feats: &Obj<'py>,
    tags: &Obj<'py>,
    geometry: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let mg = py.import("mapgeom")?;
    let lanes = py.import("roadlanes")?;
    let list = py.get_type::<PyList>();
    // Keep the public callback order. The first pass populates raw OSM
    // columns, then the lane matcher may request additional way geometry.
    let f = cx.getattr("_ot_api")?.getattr("osm_join")?;
    let args = PyTuple::new(
        py,
        [
            feats.getattr("attrs")?,
            tags.clone(),
            feats.len()?.into_bound_py_any(py)?,
            feats.getattr("part_off")?,
            feats.getattr("ring_off")?,
            feats.getattr("coord_off")?,
            feats.getattr("lonlat")?,
            list.call1((cx.getattr("FLOATS")?,))?,
            list.call1((cx.getattr("TEXTS")?,))?,
            py.import("builtins")?
                .call_method1("sorted", (lanes.getattr("HIGHWAYS")?,))?,
            list.call1((cx.getattr("ONEWAY_YES")?,))?,
            cx.getattr("way_id")?,
            mg.getattr("text_column")?,
        ],
    )?;
    let ids = f.call1(args)?;
    path_lighting(cx, &mg, feats, tags, &ids)?;
    lanes.call_method1("join", (feats, tags, ids, geometry))?;
    Ok(feats.clone())
}
