//! BNGI index readers and the offline writer. Keep custom numeric and buffer
//! protocol calls in Python order. The DEM path needs only a header and one bit.
use super::bitmap::{bit, grid, offset, HEAD, MAX_ZOOM};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    prelude::*,
    types::{PyByteArray, PyBytes, PyInt, PyList, PySet, PySlice, PyTuple},
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn error(cx: &Ctx<'_>, msg: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(cx.getattr("PackError")?.call1((msg,))?))
}

// Never invoke __index__ on objects that may still receive comparisons or arithmetic.
fn integer<T>(value: &Obj<'_>) -> Option<T>
where
    T: for<'a, 'py> FromPyObject<'a, 'py>,
{
    value.cast_exact::<PyInt>().ok()?.extract().ok()
}

fn side<'py>(z: &Obj<'py>, k: &Obj<'py>) -> PyResult<Obj<'py>> {
    let delta = z.sub(k)?;
    let one = 1.into_bound_py_any(z.py())?;
    if delta.gt(0)? {
        one.lshift(delta)
    } else {
        Ok(one)
    }
}

fn layout<'py>(k: &Obj<'py>, max_zoom: &Obj<'py>) -> PyResult<(Bound<'py, PyList>, Obj<'py>)> {
    let py = k.py();
    if let (Some(k), Some(m @ 0..=MAX_ZOOM)) = (integer::<u8>(k), integer::<u8>(max_zoom)) {
        return Ok((
            PyList::new(py, (0..=m).map(|z| grid(k, z)))?,
            offset(k, m + 1).into_bound_py_any(py)?,
        ));
    }
    let out = PyList::empty(py);
    let mut off = HEAD.into_bound_py_any(py)?;
    let levels = py
        .import("builtins")?
        .call_method1("range", (max_zoom.add(1)?,))?;
    for z in levels.try_iter()? {
        let n = side(&z?, k)?;
        out.append((&off, &n))?;
        off = off.add(n.mul(&n)?.add(7)?.floor_div(8)?)?;
    }
    Ok((out, off))
}

#[pyfunction]
pub(super) fn tp_index_layout<'py>(
    _cx: &Ctx<'py>,
    k: &Obj<'py>,
    max_zoom: &Obj<'py>,
) -> PyResult<(Bound<'py, PyList>, Obj<'py>)> {
    layout(k, max_zoom)
}

fn inside<'py>(x: &Obj<'py>, y: &Obj<'py>, n: &Obj<'py>) -> PyResult<bool> {
    let zero = 0.into_bound_py_any(x.py())?;
    Ok(zero.le(x)? && x.lt(n)? && zero.le(y)? && y.lt(n)?)
}

fn triple<'py>(row: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    if let Ok(t) = row.cast_exact::<PyTuple>() {
        if t.len() == 3 {
            return t.extract();
        }
    }
    // Unpack just one item beyond the third to detect excess, even on infinite iterators.
    let mut it = match row.try_iter() {
        Err(err)
            if err.is_instance_of::<PyTypeError>(row.py())
                && !row.get_type().hasattr("__iter__")?
                && !row.get_type().hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                row.get_type().name()?
            )));
        }
        value => value?,
    };
    let mut take = |i| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 3, got {i})"))
        })
    };
    let out = (take(0)?, take(1)?, take(2)?);
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        ));
    }
    Ok(out)
}

// build_mt_packs passes a plain set of integer triples. Stream its bits into the
// final bytes object without a second bitmap. A set has no iteration callbacks,
// so a nonstandard row can restart in protocol order before invoking user code.
fn build_set<'py>(k: u8, m: u8, packs: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let mut ordinary = true;
    let data = PyBytes::new_with(packs.py(), offset(k, m + 1) as usize, |buf| {
        buf[..4].copy_from_slice(b"BNGI");
        buf[4..HEAD].copy_from_slice(&[1, k, m, 0]);
        for row in packs.try_iter()? {
            let item = row?;
            let entry = item.cast_exact::<PyTuple>().ok().and_then(|t| {
                if t.len() != 3 {
                    return None;
                }
                let z: u8 = integer(&t.get_item(0).ok()?)?;
                if z > m {
                    return None;
                }
                bit(
                    grid(k, z),
                    integer(&t.get_item(1).ok()?)?,
                    integer(&t.get_item(2).ok()?)?,
                )
            });
            let Some((idx, mask)) = entry else {
                ordinary = false;
                break;
            };
            buf[idx as usize] |= mask;
        }
        Ok(())
    })?;
    Ok(ordinary.then_some(data.into_any()))
}

#[pyfunction]
pub(super) fn tp_index_build<'py>(
    cx: &Ctx<'py>,
    k: &Obj<'py>,
    max_zoom: &Obj<'py>,
    packs: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    // Bound the eager bytes allocation to the offline builder's zoom range.
    if packs.cast_exact::<PySet>().is_ok() {
        if let (Some(k @ 0..=6), Some(m @ 0..=12)) = (integer::<u8>(k), integer::<u8>(max_zoom)) {
            if let Some(data) = build_set(k, m, packs)? {
                return Ok(data);
            }
        }
    }
    let (levels, size) = layout(k, max_zoom)?;
    let data = py.get_type::<PyByteArray>().call1((size,))?;
    let header = cx.getattr("INDEX_HEAD")?.call_method1(
        "pack",
        (
            cx.getattr("INDEX_MAGIC")?,
            cx.getattr("VERSION")?,
            k,
            max_zoom,
            0,
        ),
    )?;
    data.set_item(PySlice::new(py, 0, HEAD as isize, 1), header)?;
    for row in packs.try_iter()? {
        let (z, x, y) = triple(&row?)?;
        let level = levels.as_any().get_item(&z)?;
        // A malformed slice zoom returns a list. Unpack it before grid validation.
        let (off, n): (Obj, Obj) = if let Ok(items) = level.cast_exact::<PyList>() {
            match items.len() {
                2 => (items.get_item(0)?, items.get_item(1)?),
                count @ 0..=1 => {
                    return Err(PyValueError::new_err(format!(
                        "not enough values to unpack (expected 2, got {count})"
                    )))
                }
                _ => {
                    return Err(PyValueError::new_err(
                        "too many values to unpack (expected 2)",
                    ))
                }
            }
        } else {
            level.extract()?
        };
        if !inside(&x, &y, &n)? {
            let msg = PyTuple::new(py, [z, x, y])?;
            let text = "pack {}/{}/{} outside the grid"
                .into_bound_py_any(py)?
                .call_method1("format", msg)?;
            return Err(error(cx, text.extract()?)?);
        }
        let i = y.mul(n)?.add(x)?;
        let key = off.add(i.rshift(3)?)?;
        let old = data.get_item(&key)?;
        data.set_item(
            key,
            old.bitor(1.into_bound_py_any(py)?.lshift(i.bitand(7)?)?)?,
        )?;
    }
    py.get_type::<PyBytes>().call1((data,))
}

// Exact immutable bytes need no struct allocation. Delegate short or other buffers
// to struct so memoryview handling and malformed-buffer errors remain identical.
fn header<'py>(cx: &Ctx<'py>, data: &Obj<'py>) -> PyResult<([u8; 4], u8, u8, u8)> {
    if let Ok(bytes) = data.cast_exact::<PyBytes>() {
        if let &[a, b, c, d, v, k, m, _, ..] = bytes.as_bytes() {
            return Ok(([a, b, c, d], v, k, m));
        }
    }
    let raw = cx
        .getattr("INDEX_HEAD")?
        .call_method1("unpack_from", (data, 0))?;

    Ok((
        raw.get_item(0)?.extract()?,
        raw.get_item(1)?.extract()?,
        raw.get_item(2)?.extract()?,
        raw.get_item(3)?.extract()?,
    ))
}

#[pyfunction]
pub(super) fn tp_index_check<'py>(cx: &Ctx<'py>, data: &Obj<'py>) -> PyResult<(u8, u8)> {
    if data.len()? < HEAD {
        return Err(error(cx, "short index")?);
    }
    let (magic, version, k, m) = header(cx, data)?;
    if &magic != b"BNGI" || version != 1 || k > 6 || m > MAX_ZOOM {
        return Err(error(cx, "not a pack index")?);
    }
    if data.len()? as u64 != offset(k, m + 1) {
        return Err(error(cx, "index of the wrong size")?);
    }
    Ok((k, m))
}

#[pyfunction]
pub(super) fn tp_index_has<'py>(
    cx: &Ctx<'py>,
    data: &Obj<'py>,
    z: &Obj<'py>,
    px: &Obj<'py>,
    py: &Obj<'py>,
) -> PyResult<bool> {
    // This is a query, not index_check. Do not reject unknown magic, version or trailing bytes.
    let (_, _, k, m) = header(cx, data)?;
    if let (Some(z @ 0..=MAX_ZOOM), Some(x), Some(y)) =
        (integer::<u8>(z), integer::<i64>(px), integer::<i64>(py))
    {
        if z > m {
            return Ok(false);
        }
        let Some((idx, mask)) = bit(grid(k, z), x, y) else {
            return Ok(false);
        };
        if let Ok(b) = data.cast_exact::<PyBytes>() {
            if let Some(v) = usize::try_from(idx).ok().and_then(|i| b.as_bytes().get(i)) {
                return Ok(v & mask != 0);
            }
        }
    }
    let gil = cx.py();
    if !(0.into_bound_py_any(gil)?.le(z)? && z.le(m)?) {
        return Ok(false);
    }
    let key = k.into_bound_py_any(gil)?;
    let n = side(z, &key)?;
    if !inside(px, py, &n)? {
        return Ok(false);
    }
    // Odd headers can expose zooms up to 255. Use host arbitrary precision there.
    let levels = gil.import("builtins")?.call_method1("range", (z,))?;
    let mut off = HEAD.into_bound_py_any(gil)?;
    for zz in levels.try_iter()? {
        let d = side(&zz?, &key)?;
        off = off.add(d.mul(&d)?.add(7)?.floor_div(8)?)?;
    }
    let i = py.mul(n)?.add(px)?;
    data.get_item(off.add(i.rshift(3)?)?)?
        .rshift(i.bitand(7)?)?
        .bitand(1)?
        .is_truthy()
}
