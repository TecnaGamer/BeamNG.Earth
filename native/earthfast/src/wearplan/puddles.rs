//! Prepare road profiles for the native water planner. The skin uses the same
//! ordered quads for surface texture coordinates and for the tyre lookup.
use numpy::{PyArray1, PyArrayMethods};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PySlice, PyTuple},
    IntoPyObjectExt,
};
type Obj<'a> = Bound<'a, PyAny>;
type List<'a> = Bound<'a, PyList>;
type Ctx<'a> = Bound<'a, PyModule>;
fn unpack<'py, const N: usize>(row: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let mut it = match row.try_iter() {
        Ok(it) => it,
        Err(e)
            if e.is_instance_of::<PyTypeError>(row.py())
                && !row.hasattr("__iter__")?
                && !row.hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                row.get_type().name()?
            )))
        }
        Err(e) => return Err(e),
    };
    let mut fields = Vec::with_capacity(N);
    for i in 0..N {
        fields.push(it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {i})"
            ))
        })?);
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(fields.try_into().unwrap())
}

fn floats<'p>(np: &Obj<'p>, v: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = np.py();
    np.call_method1(
        intern!(py, "asarray"),
        (v, np.getattr(intern!(py, "float64"))?),
    )
}
fn contiguous<'p>(np: &Obj<'p>, v: &Obj<'p>) -> PyResult<Obj<'p>> {
    np.call_method1(intern!(np.py(), "ascontiguousarray"), (v,))
}
fn prefix(py: Python<'_>, n: usize) -> PyResult<Obj<'_>> {
    py.get_type::<PySlice>().call1((n,))
}

// Build bounding boxes only for the version with an exclusion predicate.
// Roads without puddles can still block a puddle on a neighbouring road.
fn exclusions<'p>(
    roads: &Obj<'p>,
    pts: &List<'p>,
    paved: &[bool],
    exclude: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = roads.py();
    let out = PyList::empty(py);
    if exclude.is_none() {
        return Ok(out);
    }
    let mut boxes = Vec::with_capacity(pts.len());
    let all = PySlice::full(py);
    for q in pts.iter() {
        let bound = |axis: usize, key: &str| -> PyResult<f64> {
            q.get_item((&all, axis))?.call_method0(key)?.extract()
        };
        boxes.push([
            bound(0, "min")?,
            bound(1, "min")?,
            bound(0, "max")?,
            bound(1, "max")?,
        ]);
    }
    let ids = PyList::empty(py);
    for r in roads.try_iter()? {
        ids.append(r?.get_item(0)?)?;
    }
    for (a, ba) in boxes.iter().enumerate() {
        if !paved[a] {
            continue;
        }
        for (b, bb) in boxes.iter().enumerate() {
            if a != b
                && ba[0] <= bb[2] + 20.0
                && bb[0] <= ba[2] + 20.0
                && ba[1] <= bb[3] + 20.0
                && bb[1] <= ba[3] + 20.0
                && exclude
                    .call1((ids.get_item(a)?, ids.get_item(b)?))?
                    .is_truthy()?
            {
                out.append((a, b))?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn rw_puddle_chunks<'p>(
    cx: &Ctx<'p>,
    roads: &Obj<'p>,
    seen: &Obj<'p>,
    b: &Obj<'p>,
    has_sidewalks: &Obj<'p>,
    exclude: &Obj<'p>,
    skip: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = cx.py();
    if !cx.getattr("PUDDLES")?.is_truthy()? || !roads.is_truthy()? {
        return Ok(PyList::empty(py));
    }
    let fast = PyModule::import(py, "fast")?;
    let module = PyModule::import(py, "roads")?;
    fast.call_method1("require", (639, "puddle_plan"))?;
    let np = cx.getattr(intern!(py, "np"))?;
    let float = py.get_type::<PyFloat>();
    let f = |x: f64| PyFloat::new(py, x).into_any();
    let pts = PyList::empty(py);
    let mut off = vec![0usize];
    let rows = PyList::empty(py);
    let mut gutter = Vec::new();
    let mut flags = Vec::new();
    let all = PySlice::full(py);
    let xyz = prefix(py, 3)?;
    for row in roads.try_iter()? {
        let [fid, sp, path, _lon] = unpack(&row?)?;
        let p = floats(&np, &path)?;
        pts.append(p.get_item((&all, &xyz))?)?;
        off.push(off.last().unwrap() + p.len()?);
        let hw = float
            .call1((sp.getattr(intern!(py, "width"))?,))?
            .extract::<f64>()?
            / 2.;
        let paved = module
            .getattr(intern!(py, "BUILT"))?
            .contains(sp.getattr(intern!(py, "kind"))?)?
            && !skip.contains(&fid)?
            && p.len()? >= 2;
        let (drive, lanes, doff) = if paved {
            let [d, n] = unpack(&module.call_method1(intern!(py, "lane_layout"), (&sp,))?)?;
            (
                d,
                n,
                module.call_method1(intern!(py, "driving_offset"), (&sp,))?,
            )
        } else {
            (f(2. * hw), 1.into_bound_py_any(py)?, f(0.))
        };
        let (feats, idx) = if seen.contains(&fid)? {
            (
                seen.get_item(&fid)?.get_item(0)?,
                seen.get_item(&fid)?.get_item(1)?,
            )
        } else {
            (py.None().into_bound(py), 0.into_bound_py_any(py)?)
        };
        rows.append(PyTuple::new(
            py,
            [
                f(hw),
                float.call1((drive,))?,
                float.call1((doff,))?,
                float.call1((lanes,))?,
                f(sp.getattr(intern!(py, "oneway"))?.is_truthy()? as u8 as f64),
                float.call1((cx
                    .getattr(intern!(py, "CLASS_CODE"))?
                    .call_method1(intern!(py, "get"), (sp.getattr(intern!(py, "cls"))?, 7))?,))?,
                float.call1((sp
                    .getattr(intern!(py, "surf"))?
                    .rich_compare(intern!(py, "concrete"), pyo3::basic::CompareOp::Eq)?,))?,
                f(sp.getattr(intern!(py, "urban"))?.is_truthy()? as u8 as f64),
                cx.call_method1(intern!(py, "_condition"), (feats, idx))?,
                float.call1((cx.call_method1(intern!(py, "_seed"), (&fid,))?,))?,
                f(paved as u8 as f64),
                f(0.),
                f(hw).add(cx.getattr(intern!(py, "CUT_MARGIN"))?)?,
                f(0.),
                f(0.),
            ],
        )?)?;
        flags.push(paved);
        gutter.push(i32::from(
            paved && has_sidewalks.call1((&sp,))?.is_truthy()?,
        ));
    }
    if !flags.contains(&true) {
        return Ok(PyList::empty(py));
    }
    let excl = exclusions(roads, &pts, &flags, exclude)?;
    let ef = fast.getattr("_ef")?;
    let int = np.getattr("int64")?;
    let plan = ef.call_method1(
        "puddle_plan",
        (
            contiguous(&np, &np.call_method1("concatenate", (&pts,))?)?,
            np.call_method1("asarray", (off, &int))?,
            contiguous(
                &np,
                &floats(&np, rows.as_any())?.call_method1("reshape", (-1, cx.getattr("NA")?))?,
            )?,
            np.call_method1("asarray", (excl, int))?
                .call_method1("reshape", (-1, 2))?,
            floats(&np, b)?.get_item(prefix(py, 4)?)?,
            np.call_method1("asarray", (gutter, np.getattr("uint8")?))?,
        ),
    )?;
    let [points, offsets, attrs] = unpack(&plan)?;
    quads(cx, &np, &points, &offsets, &attrs)
}

fn quads<'p>(
    cx: &Ctx<'p>,
    np: &Obj<'p>,
    points: &Obj<'p>,
    offsets: &Obj<'p>,
    attrs: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = cx.py();
    let count = attrs.len()?;
    let out = PyList::empty(py);
    if count == 0 {
        return Ok(out);
    }
    let cells = cx.getattr("PUDDLE_CELLS")?;
    let corners = PyList::empty(py);
    let uvs = PyList::empty(py);
    let xyz = prefix(py, 3)?;
    let int = py.get_type::<PyInt>();
    let slice = py.get_type::<PySlice>();
    // Puddle plans normally cover the entire vertex buffer in order. In
    // that case round the buffer in one NumPy call, retaining its exact
    // decimal rounding and signed zeros. Honour custom offset ranges too.
    let dense = if let Ok(o) = offsets.cast_exact::<PyArray1<i64>>() {
        let view = o.try_readonly()?;
        let a = view.as_array();
        a.len() == count + 1
            && a[0] == 0
            && a[count] == points.len()? as i64
            && (0..count).all(|k| a[k] <= a[k + 1])
    } else {
        false
    };
    for k in 0..count {
        let index = int
            .call1((attrs.get_item(k)?.get_item(4)?,))?
            .rem(cells.len()?)?;
        let [u0, v0, u1, v1] = unpack(&cells.get_item(index)?)?;
        if !dense {
            let range = slice.call1((offsets.get_item(k)?, offsets.get_item(k + 1)?))?;
            let part = points.get_item((range, &xyz))?;
            let rounded = np
                .call_method1("round", (part, 3))?
                .call_method0("tolist")?;
            corners.call_method1("extend", (rounded,))?;
        }
        for (u, v) in [(&u0, &v1), (&u1, &v1), (&u1, &v0), (&u0, &v0)] {
            uvs.append(PyList::new(py, [u, v])?)?;
        }
    }
    let corners = if dense {
        let part = points.get_item((PySlice::full(py), xyz))?;
        np.call_method1("round", (part, 3))?
            .call_method0("tolist")?
    } else {
        corners.into_any()
    };
    if !corners.is_truthy()? {
        return Ok(out);
    }
    let c = PyDict::new(py);
    c.set_item("m", cx.getattr("PUDDLE_MATERIAL")?)?;
    c.set_item("p", 8)?;
    c.set_item("layer", "puddle")?;
    c.set_item("wear", 1)?;
    c.set_item("puddle", 1)?;
    c.set_item("w", 0.)?;
    c.set_item("tl", 1.)?;
    c.set_item("n", PyList::empty(py))?;
    c.set_item("poly", corners)?;
    c.set_item("uvq", uvs)?;
    c.set_item("quads", 1)?;
    out.append(c)?;
    Ok(out)
}

#[pyfunction]
pub(super) fn rw_puddle_spots<'p>(
    cx: &Ctx<'p>,
    chunks: &Obj<'p>,
    mesh: &Obj<'p>,
    origin: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = cx.py();
    let fast = PyModule::import(py, "fast")?;
    let mut polys = Vec::new();
    for item in chunks.try_iter()? {
        let c = item?;
        let has = |k: &str| c.call_method1(intern!(py, "get"), (k,))?.is_truthy();
        if has("puddle")? && has("quads")? && has("poly")? && has("uvq")? {
            polys.push(c);
        }
    }
    if polys.is_empty() || mesh.is_none() || mesh.get_item(0)?.len()? == 0 {
        return Ok(PyList::empty(py));
    }
    fast.call_method1("require", (641, "puddle_spots"))?;
    let np = cx.getattr(intern!(py, "np"))?;
    let all = PySlice::full(py);
    let xy = prefix(py, 2)?;
    let gather = |key: &str| {
        let arrays = PyList::empty(py);
        for c in &polys {
            arrays.append(floats(&np, &c.get_item(key)?)?.get_item((&all, &xy))?)?;
        }
        contiguous(&np, &np.call_method1("concatenate", (arrays,))?)
    };
    let poly = gather("poly")?;
    let uv = gather("uvq")?;
    let xyz = prefix(py, 3)?;
    let spots = fast.getattr("_ef")?.call_method1(
        "puddle_spots",
        (
            poly,
            uv,
            contiguous(
                &np,
                &floats(&np, &mesh.get_item(0)?)?.get_item((&all, &xyz))?,
            )?,
            floats(&np, origin)?.get_item(xyz)?,
        ),
    )?;
    // Float64.tolist already emits Python floats. Only the eighth field
    // needs a type conversion. Reuse the list rather than building two.
    let out = floats(&np, &spots)?
        .call_method0("ravel")?
        .call_method0("tolist")?
        .cast_into::<PyList>()?;
    let int = py.get_type::<PyInt>();
    for k in (7..out.len()).step_by(8) {
        out.set_item(k, int.call1((out.get_item(k)?,))?)?;
    }
    Ok(out)
}
