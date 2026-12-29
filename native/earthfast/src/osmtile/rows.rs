//! Decoded Layercake row groups and shard tiles share the same file-order
//! selection. Column decoding and tag extraction stay in osmrows.
use super::core::unpack;
use numpy::{Element, IntoPyArray, PyArray1, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::PyTypeError,
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PySet, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

// Discard a speculative scan if any double could signal during a NumPy
// float32 conversion. Leave overflow, underflow and invalid to seterr.
fn narrow(x: f64) -> Option<f32> {
    if x == 0. || (f32::MIN_POSITIVE as f64..=f32::MAX as f64).contains(&x.abs()) {
        Some(x as f32)
    } else {
        None
    }
}

fn scan<T: Element + Copy>(
    cols: &[Obj<'_>; 4],
    b: [f32; 4],
    cast: impl Fn(T) -> Option<f32>,
) -> Option<Vec<i64>> {
    let read = |i: usize| {
        let a = cols[i].cast_exact::<PyArray1<T>>().ok()?;
        if !a.is_aligned() || !a.is_c_contiguous() {
            return None;
        }
        a.try_readonly().ok()
    };
    let (a, c, d, e) = (read(0)?, read(1)?, read(2)?, read(3)?);
    let (left, right, bottom, top) = (
        a.as_slice().ok()?,
        c.as_slice().ok()?,
        d.as_slice().ok()?,
        e.as_slice().ok()?,
    );
    let n = left.len();
    if right.len() != n || bottom.len() != n || top.len() != n {
        return None;
    }
    let mut selected = Vec::new();
    for i in 0..n {
        // Evaluate every cast, including for excluded rows.
        let keep = (cast(left[i])? <= b[2])
            & (cast(right[i])? >= b[0])
            & (cast(bottom[i])? <= b[3])
            & (cast(top[i])? >= b[1]);
        if keep {
            selected.push(i as i64);
        }
    }
    Some(selected)
}

fn ordinary(t: &Obj<'_>, bounds: &[Obj<'_>; 4]) -> Option<Vec<i64>> {
    let table = t.cast_exact::<PyDict>().ok()?;
    let mut b = [0.; 4];
    for (out, x) in b.iter_mut().zip(bounds) {
        if !x.is_exact_instance_of::<PyFloat>() && !x.is_exact_instance_of::<PyInt>() {
            return None;
        }
        *out = narrow(x.extract::<f64>().ok()?)?;
    }
    let py = t.py();
    let cols = [
        table.get_item(intern!(py, "bx0")).ok()??,
        table.get_item(intern!(py, "bx1")).ok()??,
        table.get_item(intern!(py, "by0")).ok()??,
        table.get_item(intern!(py, "by1")).ok()??,
    ];
    if cols[0].is_exact_instance_of::<PyArray1<f32>>() {
        scan(&cols, b, Some)
    } else {
        scan(&cols, b, narrow)
    }
}

fn indices<'py>(np: &Obj<'py>, t: &Obj<'py>, bounds: [Obj<'py>; 4]) -> PyResult<Obj<'py>> {
    let py = t.py();
    if let Some(indices) = ordinary(t, &bounds) {
        return Ok(indices.into_pyarray(py).into_any());
    }
    // Preserve array subclass arithmetic, broadcasts, conversion order
    // and error behavior for irregular columns and non-scalar bounds.
    let dtype = np.getattr(intern!(py, "float32"))?;
    let compare = |name: &str, i: usize, op| {
        let column = t
            .get_item(name)?
            .call_method1(intern!(py, "astype"), (&dtype,))?;
        column.rich_compare(dtype.call1((&bounds[i],))?, op)
    };
    let mask = compare("bx0", 2, CompareOp::Le)?
        .bitand(compare("bx1", 0, CompareOp::Ge)?)?
        .bitand(compare("by0", 3, CompareOp::Le)?)?
        .bitand(compare("by1", 1, CompareOp::Ge)?)?;
    np.call_method1(intern!(py, "flatnonzero"), (mask,))
}

#[pyfunction]
pub(super) fn ot_cell_rows<'py>(
    cx: &Ctx<'py>,
    t: &Obj<'py>,
    bounds: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if t.is_none() || t.get_item(intern!(py, "id"))?.len()? == 0 {
        return Ok(PyList::empty(py).into_any());
    }
    let mut missing = Vec::new();
    for col in cx.getattr(intern!(py, "OPTIONAL_TEXT"))?.try_iter()? {
        let col = col?;
        if !t.contains(col.add("_ok")?)? {
            missing.push(col);
        }
    }
    let np = cx.getattr(intern!(py, "np"))?;
    let complete;
    let t = if missing.is_empty() {
        t
    } else {
        let n = t.get_item(intern!(py, "id"))?.len()?;
        complete = py.get_type::<PyDict>().call1((t,))?;
        let zeros = intern!(py, "zeros");
        for col in missing {
            let ok = np.call_method1(zeros, (n, py.get_type::<pyo3::types::PyBool>()))?;
            let off = np.call_method1(zeros, (n + 1, np.getattr(intern!(py, "int32"))?))?;
            let data = np.call_method1(zeros, (0, np.getattr(intern!(py, "uint8"))?))?;
            complete.set_item(col.add("_ok")?, ok)?;
            complete.set_item(col.add("_off")?, off)?;
            complete.set_item(col, data)?;
        }
        &complete
    };
    let m = indices(&np, t, unpack::<4>(bounds)?)?;
    cx.call_method1(intern!(py, "_rows"), (t, m))
}

#[pyfunction]
pub(super) fn ot_lane_rows<'py>(
    cx: &Ctx<'py>,
    rows: &Obj<'py>,
    need: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let names = cx.getattr(intern!(py, "_NAMES"))?;
    let start = cx.getattr(intern!(py, "_ROW_VAL"))?;
    let idx = |key: &str| start.add(names.call_method1(intern!(py, "index"), (key,))?);
    let lanes = idx("lanes")?;
    let hw = idx("lane_hw")?;
    let bbox = [idx("bx0")?, idx("by0")?, idx("bx1")?, idx("by1")?];
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let r = row?;
        if r.get_item(&lanes)?.is_none() || r.get_item(&hw)?.is_none() {
            continue;
        }
        if !need.is_none() {
            let [x0, y0, x1, y1] = [
                r.get_item(&bbox[0])?,
                r.get_item(&bbox[1])?,
                r.get_item(&bbox[2])?,
                r.get_item(&bbox[3])?,
            ];
            let margin = intern!(py, "GEOMETRY_MARGIN_M");
            let mx = cx.getattr(margin)?;
            let cos = cx
                .getattr(intern!(py, "dnp"))?
                .getattr(intern!(py, "cos"))?;
            let radians = cx
                .getattr(intern!(py, "np"))?
                .call_method1(intern!(py, "radians"), (y0.add(&y1)?.div(2)?,))?;
            let c = py
                .get_type::<PyFloat>()
                .call1((cos.call1((radians,))?,))?
                .extract::<f64>()?;
            let dx = mx.div(111320. * c.max(0.1))?;
            let dy = cx.getattr(margin)?.div(110574.)?;
            let mut hit = false;
            for window in need.try_iter()? {
                let [a0, b0, a1, b1] = unpack::<4>(&window?)?;
                if x0.sub(&dx)?.le(a0)?
                    && x1.add(&dx)?.ge(a1)?
                    && y0.sub(&dy)?.le(b0)?
                    && y1.add(&dy)?.ge(b1)?
                {
                    hit = true;
                    break;
                }
            }
            if !hit {
                continue;
            }
        }
        out.append((
            r.get_item(cx.getattr(intern!(py, "_ROW_FRN"))?)?,
            r.get_item(0)?,
        ))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn ot_from_tile<'py>(
    cx: &Ctx<'py>,
    t: &Obj<'py>,
    bounds: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let rows = cx.call_method1(intern!(py, "cell_rows"), (t, bounds))?;
    if !rows.is_truthy()? {
        return Ok((PyDict::new(py), PyList::empty(py))
            .into_pyobject(py)?
            .into_any());
    }
    let frn = intern!(py, "_ROW_FRN");
    let extra = PyList::empty(py);
    for row in rows.try_iter()? {
        let r = row?;
        if r.get_item(1)?.is_truthy()? || r.get_item(2)?.is_truthy()? {
            extra.append(r.get_item(cx.getattr(frn)?)?)?;
        }
    }
    let inside = PyDict::new(py);
    for row in rows.try_iter()? {
        let r = row?;
        if r.get_item(1)?.is_truthy()?
            && cx
                .call_method1(intern!(py, "_maybe_outline"), (&r,))?
                .is_truthy()?
        {
            let file = r.get_item(cx.getattr(frn)?)?;
            let enclosed = t.get_item(intern!(py, "inside"))?.call_method1(
                intern!(py, "get"),
                (r.get_item(cx.getattr(frn)?)?, PyList::empty(py)),
            )?;
            inside.set_item(file, py.get_type::<PyList>().call1((enclosed,))?)?;
        }
    }
    let want = if extra.is_empty() {
        PySet::empty(py)?.into_any()
    } else {
        py.get_type::<PySet>().call1((&extra,))?.call_method1(
            intern!(py, "union"),
            PyTuple::new(py, inside.values().iter())?,
        )?
    };
    let lines = PyDict::new(py);
    for line in t.get_item(intern!(py, "lines"))?.try_iter()? {
        let [f, wid, cols, coords] = unpack::<4>(&line?)?;
        if want.contains(&f)? {
            let entry = PyDict::new(py);
            entry.set_item(intern!(py, "id"), py.get_type::<PyInt>().call1((wid,))?)?;
            // Dictionary unpacking accepts mappings only, not iterable pairs.
            if let Ok(d) = cols.cast_exact::<PyDict>() {
                entry.update(d.as_mapping())?;
            } else {
                if !cols.hasattr(intern!(py, "keys"))? {
                    return Err(PyTypeError::new_err(format!(
                        "'{}' object is not a mapping",
                        cols.get_type().name()?
                    )));
                }
                for key in cols.call_method0(intern!(py, "keys"))?.try_iter()? {
                    let key = key?;
                    entry.set_item(&key, cols.get_item(&key)?)?;
                }
            }
            entry.set_item(intern!(py, "coords"), coords)?;
            lines.set_item(f, entry)?;
        }
    }
    cx.call_method1(intern!(py, "tags_and_ways"), (rows, extra, inside, lines))
}

#[pyfunction]
pub(super) fn ot_geometry_from_tile<'py>(
    cx: &Ctx<'py>,
    t: &Obj<'py>,
    bounds: &Obj<'py>,
    need: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = cx.py();
    let geom = if t.is_none() {
        PyDict::new(py).into_any()
    } else {
        t.get_item(intern!(py, "geom"))?
    };
    let lanes = cx.getattr(intern!(py, "_lane_rows"))?;
    let rows = cx.call_method1(intern!(py, "cell_rows"), (t, bounds))?;
    let out = PyDict::new(py);
    for row in lanes.call1((rows, need))?.try_iter()? {
        let row = row?;
        let file = row.get_item(0)?;
        let way = row.get_item(1)?;
        if geom.contains(&file)? {
            out.set_item(py.get_type::<PyInt>().call1((way,))?, geom.get_item(file)?)?;
        }
    }
    Ok(out)
}
