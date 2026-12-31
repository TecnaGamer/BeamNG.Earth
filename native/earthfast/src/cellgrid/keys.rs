//! Global map-cell identifiers. Native arithmetic for ordinary CellKeys and
//! Python's operator protocols for user scalars, subclasses and unbounded ints.
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::*,
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

fn integer(value: &Obj<'_>) -> Option<i64> {
    value.cast_exact::<PyInt>().ok()?.extract().ok()
}

fn coordinates(cx: &Module<'_>, key: &Obj<'_>) -> Option<[i64; 3]> {
    if !key.is_exact_instance(&cx.getattr(intern!(cx.py(), "CellKey")).ok()?) {
        return None;
    }
    let raw = key.cast::<PyTuple>().ok()?;
    if raw.len() != 3 {
        return None;
    }
    Some([
        integer(&*raw.get_borrowed_item(0).ok()?)?,
        integer(&*raw.get_borrowed_item(1).ok()?)?,
        integer(&*raw.get_borrowed_item(2).ok()?)?,
    ])
}

#[pyfunction]
pub(super) fn cg_str<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if let Some([z, x, y]) = coordinates(cx, key) {
        return format!("{z}/{x}/{y}").into_bound_py_any(py);
    }
    // Format one at a time. A custom __format__ can update the next field.
    let field = |name| intern!(py, "{}").call_method1(intern!(py, "format"), (key.getattr(name)?,));
    let z = field("z")?;
    let x = field("x")?;
    let y = field("y")?;
    intern!(py, "/").call_method1(intern!(py, "join"), ((z, x, y),))
}

#[pyfunction]
pub(super) fn cg_quadkey<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<String> {
    let py = cx.py();
    if let Some([z, x, y]) = coordinates(cx, key) {
        if z <= 64 {
            let mut digits = String::with_capacity(z.max(0) as usize);
            for bit in (0..z).rev() {
                digits.push(char::from(
                    b'0' + ((x >> bit) & 1) as u8 + (((y >> bit) & 1) as u8 * 2),
                ));
            }
            return Ok(digits);
        }
    }
    let indices = py.get_type::<PyRange>().call1((key.getattr("z")?, 0, -1))?;
    let one = 1.into_bound_py_any(py)?;
    let mut digits = String::new();
    for i in indices.try_iter()? {
        let mask = one.lshift(i?.sub(1)?)?;
        let x = key.getattr("x")?.bitand(&mask)?.is_truthy()?;
        let y = key.getattr("y")?.bitand(mask)?.is_truthy()?;
        digits.push(char::from(b'0' + u8::from(x) + 2 * u8::from(y)));
    }
    Ok(digits)
}

#[pyfunction]
pub(super) fn cg_parent<'py>(cx: &Module<'py>, key: &Obj<'py>, z: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if let (Some([level, x, y]), Some(target)) = (coordinates(cx, key), integer(z)) {
        if let Some(shift @ 0..=63) = level.checked_sub(target) {
            return cx.call_method1(intern!(py, "CellKey"), (z, x >> shift, y >> shift));
        }
    }
    if z.gt(key.getattr("z")?)? {
        let level = intern!(py, "zoom {} is finer than ").call_method1("format", (z,))?;
        let msg = level.add(intern!(py, "{}").call_method1("format", (key.getattr("z")?,))?)?;
        return Err(PyValueError::new_err(msg.unbind()));
    }
    let shift = key.getattr("z")?.sub(z)?;
    cx.getattr("CellKey")?.call1((
        z,
        key.getattr("x")?.rshift(&shift)?,
        key.getattr("y")?.rshift(shift)?,
    ))
}

#[pyfunction]
pub(super) fn cg_neighbours<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let out = PyList::empty(py);
    if let Some([z @ 0..=62, x, y]) = coordinates(cx, key) {
        let n = 1i64 << z;
        let make = cx.getattr(intern!(py, "CellKey"))?;
        // Clip rows, wrap columns, retain duplicates at zoom zero and one.
        for dy in -1..=1 {
            let Some(row) = y.checked_add(dy).filter(|v| (0..n).contains(v)) else {
                continue;
            };
            for dx in -1..=1 {
                if dx != 0 || dy != 0 {
                    let col = x.wrapping_add(dx) & (n - 1);
                    out.append(make.call1((z, col, row))?)?;
                }
            }
        }
        return Ok(out);
    }
    for dy in -1..=1 {
        for dx in -1..=1 {
            if dx == 0 && dy == 0 {
                continue;
            }
            let row = key.getattr("y")?.add(dy)?;
            if 0.into_bound_py_any(py)?.le(&row)? && row.lt(key.getattr("n")?)? {
                out.append(cx.getattr("CellKey")?.call1((
                    key.getattr("z")?,
                    key.getattr("x")?.add(dx)?.rem(key.getattr("n")?)?,
                    key.getattr("y")?.add(dy)?,
                ))?)?;
            }
        }
    }
    Ok(out)
}

fn unpack<'py>(key: &Obj<'py>) -> PyResult<[Obj<'py>; 3]> {
    let mut it = match key.try_iter() {
        Err(e)
            if e.is_instance_of::<PyTypeError>(key.py())
                && !key.get_type().hasattr("__iter__")?
                && !key.get_type().hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                key.get_type().name()?
            )));
        }
        other => other?,
    };
    let mut item = |i| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 3, got {i})"))
        })
    };
    let items = [item(0)?, item(1)?, item(2)?];
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        ));
    }
    Ok(items)
}

#[pyfunction]
pub(super) fn cg_check<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let valid = if let Some([z, x, y]) = coordinates(cx, key) {
        (0..=24).contains(&z) && (0..1i64 << z).contains(&x) && (0..1i64 << z).contains(&y)
    } else {
        let [z, x, y] = unpack(key)?;
        let zero = 0.into_bound_py_any(py)?;
        let one = 1.into_bound_py_any(py)?;
        zero.le(&z)?
            && z.le(24)?
            && zero.le(&x)?
            && x.lt(one.lshift(&z)?)?
            && zero.le(&y)?
            && y.lt(one.lshift(z)?)?
    };
    if !valid {
        let raw = py.get_type::<PyTuple>().call1((key,))?;
        let msg = intern!(py, "cell key out of range: {!r}").call_method1("format", (raw,))?;
        return Err(PyValueError::new_err(msg.unbind()));
    }
    Ok(key.clone())
}

// The usual ASCII paths can be parsed without materialising two strings and a list.
// Retain int() handling of signed fields, whitespace, Unicode digits and long inputs.
fn path_parts(s: &str) -> Option<[u32; 3]> {
    let mut fields = s.split(['/', '_']);
    let mut values = [0; 3];
    for n in &mut values {
        let t = fields.next()?;
        if t.len() > 10 || !t.as_bytes().first()?.is_ascii_digit() {
            return None;
        }
        *n = t.parse().ok()?;
    }
    fields.next().is_none().then_some(values)
}

#[pyfunction]
pub(super) fn cg_parse<'py>(cx: &Module<'py>, text: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let key = if let Some([z, x, y]) = text
        .cast_exact::<PyString>()
        .ok()
        .and_then(|s| s.to_str().ok())
        .and_then(path_parts)
    {
        cx.call_method1(intern!(py, "CellKey"), (z, x, y))?
    } else {
        let parts = text
            .str()?
            .call_method1("replace", ("_", "/"))?
            .call_method1("split", ("/",))?;
        if parts.len()? != 3 {
            let msg = intern!(py, "not a cell key: {!r}").call_method1("format", (text,))?;
            return Err(PyValueError::new_err(msg.unbind()));
        }
        let int = py.get_type::<PyInt>();
        let mut it = parts.try_iter()?;
        let mut value = |i| {
            int.call1((it.next().transpose()?.ok_or_else(|| {
                PyValueError::new_err(format!("not enough values to unpack (expected 3, got {i})"))
            })?,))
        };
        let values = (value(0)?, value(1)?, value(2)?);
        if let Some(extra) = it.next().transpose()? {
            int.call1((extra,))?;
            return Err(PyValueError::new_err(
                "too many values to unpack (expected 3)",
            ));
        }
        cx.call_method1(intern!(py, "CellKey"), values)?
    };
    cx.call_method1(intern!(py, "check"), (key,))
}
