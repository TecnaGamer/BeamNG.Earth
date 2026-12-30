//! Append OSM-only busways and raceways to the road layer. Keep the same
//! stable id ordering, rule tables and coordinate ownership as mapgeom.
use numpy::{PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyAttributeError, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::*,
};
type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn ot_raceway_features<'py>(cx: &Module<'py>, ways: &Obj<'py>) -> PyResult<Obj<'py>> {
    cx.call_method1("_appended_features", (ways, "raceway"))
}

#[pyfunction]
pub(super) fn ot_busway_features<'py>(cx: &Module<'py>, ways: &Obj<'py>) -> PyResult<Obj<'py>> {
    let kw = PyDict::new(cx.py());
    kw.set_item("default_width", 7.0)?;
    kw.set_item("oneway", true)?;
    cx.call_method("_appended_features", (ways, "busway"), Some(&kw))
}

#[pyfunction]
fn way_id<'py>(way: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = way.py();
    let value = way.get_item(intern!(py, "id"))?;
    if value.is_exact_instance_of::<PyInt>() {
        Ok(value)
    } else {
        py.get_type::<PyInt>().call1((value,))
    }
}

fn tag<'py>(way: &Obj<'py>, field: &str, default: &str) -> PyResult<Bound<'py, PyString>> {
    let v = way.call_method1(intern!(way.py(), "get"), (field,))?;
    if v.is_truthy()? {
        v.str()
    } else {
        Ok(PyString::new(way.py(), default))
    }
}

fn width<'py>(cx: &Module<'py>, way: &Obj<'py>, default: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let parse = || {
        let raw = tag(way, "width", "")?;
        // Match a leading decimal, not a sign, unit or exponent. Use
        // Python's Unicode whitespace rules for non-ASCII tags.
        let token = if let Some(text) = raw.to_str().ok().filter(|v| v.is_ascii()) {
            let start = text.trim_start_matches(|c: char| {
                c.is_ascii_whitespace() || c == '\u{b}' || ('\u{1c}'..='\u{1f}').contains(&c)
            });
            let mut n = start.bytes().take_while(u8::is_ascii_digit).count();
            if n == 0 {
                return Ok(default.clone());
            }
            if start.as_bytes().get(n) == Some(&b'.')
                && start.as_bytes().get(n + 1).is_some_and(u8::is_ascii_digit)
            {
                n += 1 + start[n + 1..]
                    .bytes()
                    .take_while(u8::is_ascii_digit)
                    .count();
            }
            PyString::new(py, &start[..n]).into_any()
        } else {
            cx.getattr("re")?
                .call_method1("match", (r"^\s*([0-9]+(?:\.[0-9]+)?)", raw))?
                .call_method1("group", (1,))?
        };
        py.get_type::<PyFloat>().call1((token,))
    };
    match parse() {
        Err(e)
            if e.is_instance_of::<PyAttributeError>(py) || e.is_instance_of::<PyValueError>(py) =>
        {
            Ok(default.clone())
        }
        other => other,
    }
}

fn midpoint(coords: &Obj<'_>, axis: usize) -> Option<f64> {
    let a = coords.cast::<PyArray2<f64>>().ok()?;
    if a.shape()[1] != 2 || !a.is_c_contiguous() {
        return None;
    }
    let view = a.try_readonly().ok()?;
    let values = view.as_slice().ok()?;
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for row in values.chunks_exact(2) {
        let v = row[axis];
        if !v.is_finite() {
            return None;
        }
        lo = lo.min(v);
        hi = hi.max(v);
    }
    let sum = lo + hi;
    // Signed zero ties, empty arrays, overflow and non-finite data use
    // NumPy's exact reduction order, warning and exception handling.
    (sum.is_finite() && sum != 0.0).then_some(sum / 2.0)
}

fn centers<'py>(np: &Obj<'py>, coords: &Bound<'py, PyList>, axis: usize) -> PyResult<Obj<'py>> {
    let py = np.py();
    let all = py.get_type::<PySlice>().call1((py.None(),))?;
    let mut column = Vec::with_capacity(coords.len());
    for c in coords.iter() {
        let center = if let Some(v) = midpoint(&c, axis) {
            v
        } else {
            let lo = c.get_item((&all, axis))?.call_method0("min")?;
            let hi = c.get_item((&all, axis))?.call_method0("max")?;
            py.get_type::<PyFloat>()
                .call1((lo.add(hi)?,))?
                .extract::<f64>()?
                / 2.0
        };
        column.push(center);
    }
    np.call_method1("array", (column,))
}

#[pyfunction]
pub(super) fn ot_appended_features<'py>(
    cx: &Module<'py>,
    ways: &Obj<'py>,
    cls: &Obj<'py>,
    default_width: &Obj<'py>,
    oneway: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let mg = py.import("mapgeom")?;
    let opts = PyDict::new(py);
    opts.set_item("key", wrap_pyfunction!(way_id, py)?)?;
    let sorted = py
        .import("builtins")?
        .call_method("sorted", (ways,), Some(&opts))?;
    let ways = sorted.cast::<PyList>()?;
    let n = ways.len();
    if n == 0 {
        return mg.call_method1("empty", ("roads",));
    }
    let np = cx.getattr("np")?;
    let f64_type = np.getattr("float64")?;
    let i64_type = np.getattr("int64")?;
    let float = py.get_type::<PyFloat>();
    let coords = PyList::empty(py);
    let mut offsets = Vec::with_capacity(n + 1);
    offsets.push(0usize);
    let flags = PyList::empty(py);
    let levels = PyList::empty(py);
    let surfaces = PyList::empty(py);
    let widths = PyList::empty(py);
    let directions = PyList::empty(py);
    for (i, w) in ways.iter().enumerate() {
        let c = np.call_method1(
            intern!(py, "asarray"),
            (w.get_item(intern!(py, "coords"))?, &f64_type),
        )?;
        coords.append(&c)?;
        offsets.push(offsets[i] + c.len()?);
        for (attr, flag) in [("bridge", "is_bridge"), ("tunnel", "is_tunnel")] {
            let value = tag(&w, attr, "no")?;
            if !value.as_any().eq("no")? && !value.as_any().eq("")? {
                flags.append((i, flag, py.None()))?;
            }
        }
        let level = w
            .call_method1(intern!(py, "get"), (intern!(py, "layer"),))
            .and_then(|v| float.call1((v,)));
        match level {
            Ok(v) if v.is_truthy()? => levels.append((i, v, py.None()))?,
            Ok(_) => (),
            Err(e)
                if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) =>
            {
                ()
            }
            Err(e) => return Err(e),
        }
        let sf = tag(&w, "surface", "")?.call_method0(intern!(py, "lower"))?;
        let value = if cx.getattr(intern!(py, "RACEWAY_PAVED"))?.contains(&sf)? {
            intern!(py, "paved").clone().into_any()
        } else {
            sf
        };
        surfaces.append((i, value, py.None()))?;
        let wd = width(cx, &w, default_width)?;
        if !wd.is_none() {
            widths.append((i, wd, py.None()))?;
        }
        let ow = tag(&w, "oneway", "")?.call_method0(intern!(py, "lower"))?;
        if oneway.is_truthy()? && cx.getattr(intern!(py, "ONEWAY_YES"))?.contains(&ow)? {
            directions.append((i, if ow.eq("-1")? { -1.0 } else { 1.0 }, py.None()))?;
        }
    }
    let lonlat = np.call_method1("concatenate", (&coords,))?;
    let ids = PyList::empty(py);
    for w in ways.iter() {
        let prefix = intern!(py, "osm-{}-").call_method1(intern!(py, "format"), (cls,))?;
        ids.append(
            prefix
                .add(intern!(py, "{:012d}").call_method1(intern!(py, "format"), (way_id(&w)?,))?)?,
        )?;
    }
    let text = |values: &Obj<'py>| mg.call_method1(intern!(py, "text_column"), (values,));
    let opts = PyDict::new(py);
    opts.set_item("dtype", &i64_type)?;
    let range = || np.call_method("arange", (n + 1,), Some(&opts));
    let f = mg.call_method1(
        "Features",
        (
            "roads",
            text(&ids)?,
            np.call_method1("full", (n, mg.getattr("LINE")?, np.getattr("uint8")?))?,
            range()?,
            range()?,
            np.call_method1("array", (offsets, i64_type))?,
            lonlat,
        ),
    )?;
    let attrs = PyDict::new(py);
    let repeat = |value: &Obj<'py>| text(&PyList::new(py, [value])?.as_any().mul(n)?);
    attrs.set_item("class", repeat(cls)?)?;
    attrs.set_item("subtype", repeat(intern!(py, "road"))?)?;
    attrs.set_item("subclass", repeat(intern!(py, ""))?)?;
    let names = PyList::empty(py);
    for w in ways.iter() {
        names.append(w.call_method1(intern!(py, "get"), (intern!(py, "name"),))?)?;
    }
    attrs.set_item("name", text(&names)?)?;
    attrs.set_item("src_dataset", repeat(intern!(py, "OpenStreetMap"))?)?;
    let records = PyList::empty(py);
    for w in ways.iter() {
        records
            .append(intern!(py, "w{}@0").call_method1(intern!(py, "format"), (way_id(&w)?,))?)?;
    }
    attrs.set_item("src_record", text(&records)?)?;
    attrs.set_item("cx", centers(&np, &coords, 0)?)?;
    attrs.set_item("cy", centers(&np, &coords, 1)?)?;
    f.setattr("attrs", &attrs)?;
    let rules = PyDict::new(py);
    let rule = intern!(py, "rule_table");
    rules.set_item("flags", mg.call_method1(rule, (flags,))?)?;
    rules.set_item("level", mg.call_method1(rule, (levels, "float"))?)?;
    rules.set_item("surface", mg.call_method1(rule, (surfaces,))?)?;
    rules.set_item("width", mg.call_method1(rule, (widths, "float"))?)?;
    f.setattr("rules", &rules)?;
    if oneway.is_truthy()? {
        rules.set_item("oneway", mg.call_method1(rule, (directions, "float"))?)?;
    }
    f.setattr(
        "clipped",
        np.call_method1("zeros", (n, py.get_type::<PyBool>()))?,
    )?;
    let lanes = py.import("roadlanes")?;
    let counted = PyList::empty(py);
    for w in ways.iter() {
        let count = lanes.getattr(intern!(py, "count"))?;
        counted.append(
            count.call1((w.call_method1(intern!(py, "get"), (intern!(py, "lanes"),))?,))?,
        )?;
    }
    let lane_values = PyList::empty(py);
    for v in counted.iter() {
        lane_values.append(if v.is_none() {
            np.getattr(intern!(py, "nan"))?
        } else {
            float.call1((v,))?
        })?;
    }
    attrs.set_item(
        "osm_lanes",
        np.call_method1("array", (lane_values, f64_type))?,
    )?;
    Ok(f)
}

#[pyfunction]
pub(super) fn ot_linestring<'py>(cx: &Module<'py>, wkb: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    if wkb.len()? < 9 {
        return Ok(None);
    }
    let py = cx.py();
    if let Ok(data) = wkb.cast_exact::<PyBytes>() {
        let raw = data.as_bytes();
        let little = raw[0] == 1;
        let word = |i| {
            let b = [raw[i], raw[i + 1], raw[i + 2], raw[i + 3]];
            if little {
                u32::from_le_bytes(b)
            } else {
                u32::from_be_bytes(b)
            }
        };
        if word(1) != 2 {
            return Ok(None);
        }
        let n = word(5) as usize;
        if n > (raw.len() - 9) / 16 {
            return Ok(None);
        }
        let np = cx.getattr(intern!(py, "np"))?;
        let out = np.call_method1(
            intern!(py, "empty"),
            ((n, 2), np.getattr(intern!(py, "float64"))?),
        )?;
        let array = out.cast::<PyArray2<f64>>()?;
        {
            let mut view = array
                .try_readwrite()
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
            let dst = view
                .as_slice_mut()
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
            let decode = if little {
                f64::from_le_bytes
            } else {
                f64::from_be_bytes
            };
            for (v, b) in dst.iter_mut().zip(raw[9..].chunks_exact(8)) {
                *v = decode(b.try_into().unwrap());
            }
        }
        return Ok(Some(out));
    }
    // Arbitrary buffer exporters keep the Python buffer protocol and errors.
    let little = wkb.get_item(0)?.eq(1)?;
    let fmt = if little { "<I" } else { ">I" };
    let unpack = py.import("struct")?.getattr("unpack_from")?;
    let word = |i| unpack.call1((fmt, wkb, i))?.get_item(0)?.extract::<u32>();
    if word(1)? != 2 {
        return Ok(None);
    }
    let n = word(5)? as usize;
    if n > (wkb.len()?.saturating_sub(9)) / 16 {
        return Ok(None);
    }
    let np = cx.getattr("np")?;
    let kw = PyDict::new(py);
    kw.set_item("dtype", if little { "<f8" } else { ">f8" })?;
    kw.set_item("count", 2 * n)?;
    kw.set_item("offset", 9)?;
    Ok(Some(
        np.call_method("frombuffer", (wkb,), Some(&kw))?
            .call_method1("reshape", (n, 2))?
            .call_method1("astype", (np.getattr("float64")?,))?,
    ))
}
