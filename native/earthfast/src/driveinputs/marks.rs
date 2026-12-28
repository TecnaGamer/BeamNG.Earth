//! Map nodes to markings. Keep all geometry in the same precision as the road kernels.
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{IntoPyDict, PyDict, PyFloat, PyInt, PyList, PySet, PySlice, PyString, PyTuple},
};
type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;
type List<'py> = Bound<'py, PyList>;

fn fields<'py, const N: usize>(item: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let py = item.py();
    let mut it = match item.try_iter() {
        Ok(it) => it,
        Err(e)
            if e.is_instance_of::<PyTypeError>(py)
                && !item.hasattr("__iter__")?
                && !item.hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                item.get_type().name()?
            )))
        }
        Err(e) => return Err(e),
    };
    let mut result = Vec::with_capacity(N);
    for i in 0..N {
        result.push(it.next().transpose()?.ok_or_else(|| {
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
    Ok(result.try_into().unwrap())
}
fn number(v: &Obj<'_>) -> PyResult<f64> {
    v.py().get_type::<PyFloat>().call1((v,))?.extract()
}
fn country_code<'py>(country: &Obj<'py>) -> PyResult<Obj<'py>> {
    if country.is_truthy()? {
        country.str()?.call_method0("upper")
    } else {
        Ok(PyString::new(country.py(), "").into_any())
    }
}
fn xy(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.get_type::<PySlice>().call1((2,))
}
fn array64<'py>(np: &Module<'py>, v: &Obj<'py>) -> PyResult<Obj<'py>> {
    np.call_method1(
        intern!(np.py(), "asarray"),
        (v, np.getattr(intern!(np.py(), "float64"))?),
    )
}
fn hypot<'py>(dnp: &Module<'py>, coords: &Obj<'py>) -> PyResult<Obj<'py>> {
    let args = coords.py().get_type::<PyTuple>().call1((coords,))?;
    dnp.getattr(intern!(dnp.py(), "hypot"))?
        .call1(args.cast_into::<PyTuple>()?)
}

#[pyfunction]
pub(super) fn df_arms_near<'py>(
    cx: &Module<'py>,
    arms: &Obj<'py>,
    pts: &Obj<'py>,
    spec_of: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = cx.py();
    let dnp = PyModule::import(py, "dnp")?;
    let np = PyModule::import(py, "numpy")?;
    let out = PyList::empty(py);
    if pts.is_none() || pts.is_empty()? {
        return Ok(out);
    }
    let all = PySlice::full(py);
    let axis = [("axis", 0)].into_py_dict(py)?;
    for arm in arms.try_iter()? {
        let a = arm?;
        let line = array64(&np, &a.get_item(2)?)?;
        let delta = np.call_method("diff", (line.get_item((&all, xy(py)?))?,), Some(&axis))?;
        let sums = np.call_method1("cumsum", (hypot(&dnp, &delta.getattr("T")?)?,))?;
        let s = np.getattr("r_")?.get_item((0., sums))?;
        let distance = number(&s.get_item(-1)?)?;
        let limit = cx.getattr("ARM_NEAR_M")?.extract::<f64>()?;
        let stop = if limit < distance { limit } else { distance };
        let stations = np.call_method1("arange", (0., stop + 1e-9, 1.))?;
        if stations.is_empty()? {
            continue;
        }
        let samples = PyList::empty(py);
        for k in 0..2 {
            samples
                .append(dnp.call_method1("interp", (&stations, &s, line.get_item((&all, k))?))?)?;
        }
        let along = np.call_method1("stack", (samples, 1))?;
        let offset = |k: i32| {
            along
                .get_item((&all, py.None(), k))?
                .sub(pts.get_item((py.None(), &all, k))?)
        };
        let distances = dnp.call_method1("hypot", (offset(0)?, offset(1)?))?;
        let nearest = number(&distances.call_method0("min")?)?;
        let radius = spec_of
            .call1((&a,))?
            .getattr("width")?
            .div(2)?
            .add(cx.getattr("ARM_OFF_M")?)?;
        if radius.ge(nearest)? {
            out.append(a)?;
        }
    }
    Ok(out)
}

// Fast path for contiguous arrays returned by the two existing geometry kernels.
// Preserve NumPy ownership, stride and dtype without an intermediate stack of rows.
fn dash_quad<'py>(p: &Obj<'py>, h: &Obj<'py>) -> Option<Bound<'py, PyArray2<f64>>> {
    let points = p.cast::<PyArray2<f64>>().ok()?;
    let half = h.cast::<PyArray1<f64>>().ok()?;
    if points.shape()[1] != 3
        || points.shape()[0] == 0
        || !points.is_aligned()
        || !half.is_aligned()
        || !points.is_c_contiguous()
    {
        return None;
    }
    let points = points.try_readonly().ok()?;
    let half = half.try_readonly().ok()?;
    let line = points.as_slice().ok()?;
    let h = half.as_slice().ok()?;
    if h.len() != 3 || !h.iter().all(|x| x.is_finite() && x.abs() <= 1.) {
        return None;
    }
    let first = &line[..3];
    let last = &line[line.len() - 3..];
    if !first.iter().chain(last).all(|x| x.is_finite()) {
        return None;
    }
    let quad = PyArray2::<f64>::zeros(p.py(), [4, 3], false);
    {
        let mut write = quad.try_readwrite().ok()?;
        let out = write.as_slice_mut().ok()?;
        for i in 0..3 {
            out[i] = first[i] + h[i];
            out[i + 3] = last[i] + h[i];
            out[i + 6] = last[i] - h[i];
            out[i + 9] = first[i] - h[i];
        }
    }
    Some(quad)
}

fn draped<'py>(p: &Obj<'py>) -> Option<Bound<'py, PyArray2<f64>>> {
    let points = p.cast::<PyArray2<f64>>().ok()?;
    if points.shape()[1] != 2 || !points.is_c_contiguous() || !points.is_aligned() {
        return None;
    }
    let len = points.shape()[0];
    let points = points.try_readonly().ok()?;
    let values = points.as_slice().ok()?;
    let out = PyArray2::<f64>::zeros(p.py(), [len, 3], false);
    {
        let mut write = out.try_readwrite().ok()?;
        let dst = write.as_slice_mut().ok()?;
        for (xy, xyz) in values.chunks_exact(2).zip(dst.chunks_exact_mut(3)) {
            xyz[..2].copy_from_slice(xy);
        }
    }
    Some(out)
}

#[pyfunction]
pub(super) fn df_double_dash<'py>(cx: &Module<'py>, lines: &Obj<'py>) -> PyResult<List<'py>> {
    let py = cx.py();
    let dnp = PyModule::import(py, "dnp")?;
    let np = PyModule::import(py, "numpy")?;
    let markings = PyModule::import(py, "markings")?;
    let out = PyList::empty(py);
    for ln in lines.try_iter()? {
        let ln = ln?;
        let a = array64(&np, &ln.get_item("a")?)?;
        let b = array64(&np, &ln.get_item("b")?)?;
        let d = b.sub(&a)?;
        let span = number(&hypot(&dnp, &d.get_item(xy(py)?)?)?)?;
        if span < cx.getattr("D1003_DASH")?.extract::<f64>()? {
            continue;
        }
        let n = d.div(span)?;
        let side = np.call_method1("array", ((n.get_item(1)?.neg()?, n.get_item(0)?, 0.),))?;
        let offset = (cx.getattr("D1003_SEP")?.extract::<f64>()?
            + cx.getattr("D1003_W")?.extract::<f64>()?)
            / 2.;
        for off in [-offset, offset] {
            let shift = side.mul(off)?;
            let pair = np.call_method1("stack", ((a.add(&shift)?, b.add(&shift)?),))?;
            let pattern = (cx.getattr("D1003_DASH")?, cx.getattr("D1003_GAP")?);
            for p in markings
                .call_method1("dashes", (pair, pattern))?
                .try_iter()?
            {
                let p = p?;
                let h = side.mul(cx.getattr("D1003_W")?)?.div(2)?;
                if let Some(quad) = dash_quad(&p, &h) {
                    out.append(quad)?;
                    continue;
                }
                let quad = (
                    p.get_item(0)?.add(&h)?,
                    p.get_item(-1)?.add(&h)?,
                    p.get_item(-1)?.sub(&h)?,
                    p.get_item(0)?.sub(&h)?,
                );
                out.append(np.call_method1("stack", (quad,))?)?;
            }
        }
    }
    Ok(out)
}

fn middle<'py>(np: &Module<'py>, mark: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = np.py();
    let end = |k: &str| {
        np.call_method1("asarray", (mark.get_item(k)?,))?
            .get_item(xy(py)?)
    };
    0.5f64
        .into_pyobject(py)?
        .as_any()
        .mul(end("a")?.add(end("b")?)?)
}
fn centres<'py>(np: &Module<'py>, marks: &List<'py>, stop: bool) -> PyResult<Obj<'py>> {
    let points = PyList::empty(np.py());
    for c in marks.iter() {
        if c.call_method1("get", ("stop",))?.is_truthy()? == stop {
            points.append(middle(np, &c)?)?;
        }
    }
    np.call_method1("array", (points,))?
        .call_method1("reshape", (-1, 2))
}
fn merge_cuts<'py>(out: &Bound<'py, PyDict>, cuts: &Obj<'py>) -> PyResult<()> {
    for kv in cuts.call_method0("items")?.try_iter()? {
        let [k, v] = fields(&kv?)?;
        out.call_method1("setdefault", (k, PyList::empty(cuts.py())))?
            .call_method1("extend", (v,))?;
    }
    Ok(())
}
fn stop_arms<'py>(furniture: &Module<'py>, arms: &List<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(furniture.py());
    for a in arms.iter() {
        out.append(a.add((furniture.getattr("G_STOP")?,))?)?;
    }
    Ok(out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn df_mapped_marks<'py>(
    cx: &Module<'py>,
    roads: &Obj<'py>,
    found: &Obj<'py>,
    crosswalks: &Obj<'py>,
    jlines: &Obj<'py>,
    _signals: &Obj<'py>,
    country: &Obj<'py>,
    left_hand: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let dnp = PyModule::import(py, "dnp")?;
    let np = PyModule::import(py, "numpy")?;
    let furniture = PyModule::import(py, "furniture")?;
    let markings = PyModule::import(py, "markings")?;
    let crossings = PyModule::import(py, "secrossings")?;
    let teeth = PyList::empty(py);
    let added = PyList::empty(py);
    if found.is_none() {
        return Ok((crosswalks, teeth, jlines, added)
            .into_pyobject(py)?
            .into_any());
    }
    let mut marks = py
        .get_type::<PyList>()
        .call1((crosswalks,))?
        .cast_into::<PyList>()?;
    let existing = centres(&np, &marks, false)?;
    let striped = PyList::empty(py);
    for pair in found.get_item("striped")?.try_iter()? {
        let [x, y] = fields(&pair?)?;
        striped.append((x, y, crossings.getattr("M15")?))?;
    }
    let input = [("crossings", striped)].into_py_dict(py)?;
    let [new, _, _] = fields(&crossings.call_method1("place", (roads, input))?)?;
    for cw in new.try_iter()? {
        let cw = cw?;
        let c = middle(&np, &cw)?;
        if !existing.is_empty()? {
            let distances = hypot(&dnp, &existing.sub(c)?.getattr("T")?)?;
            if number(&distances.call_method0("min")?)?
                < cx.getattr("SAME_CROSSWALK_M")?.extract::<f64>()?
            {
                continue;
            }
        }
        marks.append(&cw)?;
        added.append(cw)?;
    }
    // The crosswalks as the map's crossings say they are painted, none where it says unmarked.
    let styles = found.call_method1("get", ("styles",))?;
    marks = cx
        .call_method1("restyle", (&marks, styles))?
        .cast_into::<PyList>()?;
    let priority = found.get_item("priority")?;
    let all = PySlice::full(py);
    // Preserve the two priority-column reads, including shape validation.
    for flag in [1., 0.] {
        if !priority.is_empty()? {
            let mask = priority
                .get_item((&all, 2))?
                .rich_compare(flag, CompareOp::Eq)?;
            priority.get_item(mask)?.get_item((&all, xy(py)?))?;
        } else {
            np.call_method1("zeros", ((0, 2),))?;
        }
    }
    let cuts = PyDict::new(py);
    for pair in jlines.call_method0("items")?.try_iter()? {
        let [k, v] = fields(&pair?)?;
        cuts.set_item(k, py.get_type::<PyList>().call1((v,))?)?;
    }
    let lines = PyDict::new(py);
    for road in roads.try_iter()? {
        let [fid, _, pts, _] = fields(&road?)?;
        lines.set_item(fid, pts)?;
    }
    let yields = PyList::empty(py);
    let stops = PyList::empty(py);
    for pair in furniture
        .call_method1("_arms", (roads,))?
        .call_method0("items")?
        .try_iter()?
    {
        let [_, arms] = fields(&pair?)?;
        if arms.len()? < 3 {
            continue;
        }
        let mut widest: Option<Obj<'py>> = None;
        for arm in arms.try_iter()? {
            let width = arm?.get_item(1)?.getattr("width")?;
            if widest.is_none() || width.gt(widest.as_ref().unwrap())? {
                widest = Some(width)
            }
        }
        let wide = widest
            .ok_or_else(|| PyValueError::new_err("max() arg is an empty sequence"))?
            .div(2)?;
        for a in arms.try_iter()? {
            let a = a?;
            if a.get_item(1)?.getattr("kind")?.ne("paved")?
                || furniture.call_method1("_outbound", (&a,))?.is_truthy()?
            {
                continue;
            }
            let what = furniture.call_method1("_mapped_priority", (&a, &priority))?;
            if what.is_none() {
                continue;
            }
            let fid = a.get_item(0)?;
            let spec = a.get_item(1)?;
            let forward = a.get_item(4)?.is_truthy()?;
            let line = lines.as_any().get_item(a.get_item(0)?)?;
            let pts = if forward {
                line
            } else {
                line.get_item(py.get_type::<PySlice>().call1((py.None(), py.None(), -1))?)?
            };
            let arm = (fid, spec, array64(&np, &pts)?, &wide);
            let dest = if what.eq(furniture.getattr("G_YIELD")?)? {
                &yields
            } else {
                &stops
            };
            dest.append(arm)?;
        }
    }
    if !yields.is_empty() {
        let (gone, new_cuts) = if cx
            .getattr("DOUBLE_DASH")?
            .contains(country_code(country)?)?
        {
            let stop = stop_arms(&furniture, &yields)?;
            let [paint, new_cuts] = fields(
                &markings.call_method1("stop_lines", (stop, &marks, py.None(), left_hand))?,
            )?;
            teeth.call_method1("extend", (cx.call_method1("_double_dash", (&paint,))?,))?;
            let gone = PySet::empty(py)?;
            for (j, cw) in marks.iter().enumerate() {
                if !cw.call_method1("get", ("stop",))?.is_truthy()? {
                    continue;
                }
                for ln in paint.try_iter()? {
                    let ln = ln?;
                    let delta = middle(&np, &cw)?.sub(middle(&np, &ln)?)?;
                    if number(&hypot(&dnp, &delta)?)? < 6.0 {
                        gone.add(j)?;
                        break;
                    }
                }
            }
            (gone.into_any(), new_cuts)
        } else {
            let [tri, gone] =
                fields(&markings.call_method1("give_way_lines", (&yields, &marks, left_hand))?)?;
            teeth.call_method1("extend", (tri,))?;
            (gone, PyDict::new(py).into_any())
        };
        let kept = PyList::empty(py);
        for (j, cw) in marks.iter().enumerate() {
            if !gone.contains(j)? {
                kept.append(cw)?
            }
        }
        marks = kept;
        merge_cuts(&cuts, &new_cuts)?;
    }
    let stops = stop_arms(&furniture, &stops)?;
    if !stops.is_empty() {
        let have = centres(&np, &marks, true)?;
        let todo = PyList::empty(py);
        for a in stops.iter() {
            if !cx
                .call_method1("_arms_near", (PyList::new(py, [&a])?, &have))?
                .is_truthy()?
            {
                todo.append(a)?;
            }
        }
        let mapped = found.call_method1("get", ("stop_lines",))?;
        let [paint, new_cuts] =
            fields(&markings.call_method1("stop_lines", (todo, &marks, mapped, left_hand))?)?;
        marks.call_method1("extend", (paint,))?;
        merge_cuts(&cuts, &new_cuts)?;
    }
    Ok((marks, teeth, cuts, added).into_pyobject(py)?.into_any())
}

#[pyfunction]
pub(super) fn df_tile_inputs<'py>(
    cx: &Module<'py>,
    md: &Obj<'py>,
    frame: &Obj<'py>,
    keys: &Obj<'py>,
    nodes: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let enabled = |name: &str| cx.getattr(name)?.is_truthy();
    if !enabled("MARKINGS")? && !enabled("SHARDS")? && !enabled("BARRIERS")? {
        return Ok(py.None().into_bound(py));
    }
    let np = PyModule::import(py, "numpy")?;
    let out = PyDict::new(py);
    out.set_item("marks", py.None())?;
    out.set_item("nodes", PyList::empty(py))?;
    out.set_item("infra", PyList::empty(py))?;
    if enabled("BARRIERS")? {
        let infra = cx.call_method1(
            "infra_points",
            (md, keys, frame, cx.getattr("BARRIER_CLASSES")?),
        )?;
        out.set_item("infra", infra)?;
    }
    if enabled("MARKINGS")? {
        let crossing = PyModule::import(py, "secrossings")?;
        let marks = if nodes.is_none() {
            crossing.call_method1("read", (md, frame, keys))?
        } else {
            nodes.clone()
        };
        out.set_item("marks", marks)?;
    }
    if enabled("SHARDS")? {
        let tags = PyModule::import(py, "drivetags")?.call_method1("of", (md,))?;
        if !tags.is_none() && keys.is_truthy()? {
            let all = PySlice::full(py);
            let limits = PyList::empty(py);
            for k in keys.try_iter()? {
                limits.append(k?.call_method0("bounds")?)?;
            }
            let b = np.call_method1("array", (limits, np.getattr("float64")?))?;
            let bound = |i: i32, k: &str| number(&b.get_item((&all, i))?.call_method0(k)?);
            let got = tags.call_method1(
                "nodes",
                (
                    bound(1, "min")?,
                    bound(0, "min")?,
                    bound(3, "max")?,
                    bound(2, "max")?,
                ),
            )?;
            if got.is_truthy()? {
                let coords = PyList::empty(py);
                for g in got.try_iter()? {
                    let g = g?;
                    coords.append((g.get_item(1)?, g.get_item(2)?))?;
                }
                let points = np.call_method1("array", (coords, np.getattr("float64")?))?;
                let [e, n, _] = fields(&frame.call_method1(
                    "geodetic_to_enu",
                    (points.get_item((&all, 1))?, points.get_item((&all, 0))?, 0.),
                )?)?;
                let east = np.call_method1("asarray", (e,))?;
                let north = np.call_method1("asarray", (n,))?;
                let rows = PyList::empty(py);
                for entry in east.try_iter()?.zip(north.try_iter()?).zip(got.try_iter()?) {
                    let ((x, y), g) = entry;
                    let g = g?;
                    rows.append((number(&x?)?, number(&y?)?, g.get_item(3)?, g.get_item(0)?))?;
                }
                out.set_item("nodes", rows)?;
            }
        }
    }
    Ok(out.into_any())
}

#[pyfunction]
pub(super) fn df_tile_teeth<'py>(
    cx: &Module<'py>,
    roads: &Obj<'py>,
    nodes: &Obj<'py>,
    country: &Obj<'py>,
    left_hand: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = cx.py();
    let np = PyModule::import(py, "numpy")?;
    let dnp = PyModule::import(py, "dnp")?;
    let result = PyList::empty(py);
    if !nodes.is_truthy()? || !roads.is_truthy()? {
        return Ok(result);
    }
    let mut paved = Vec::new();
    let surfaces = ("paved", "cobble").into_pyobject(py)?;
    for r in roads.try_iter()? {
        let r = r?;
        if surfaces.contains(r.get_item(1)?.getattr("kind")?)? && r.get_item(2)?.len()? >= 2 {
            paved.push(r);
        }
    }
    if paved.is_empty() {
        return Ok(result);
    }
    let rows = PyList::empty(py);
    let cc = country_code(country)?;
    if cx.getattr("CALMING")?.is_truthy()? && cx.getattr("HUMP_MARK_COUNTRIES")?.contains(&cc)? {
        let calming = PyModule::import(py, "calming")?;
        let types = ("hump", "table", "cushion", "yes").into_pyobject(py)?;
        for node in nodes.try_iter()? {
            let [x, y, tags, _] = fields(&node?)?;
            if tags
                .call_method1("get", ("traffic_calming",))?
                .is_truthy()?
                && types.contains(calming.call_method1("kind_of", (&tags,))?)?
            {
                let profile = calming.call_method1("profile_of", (tags, &cc, 0.))?;
                rows.append((x, y, 1., profile.get_item(1)?, profile.get_item(2)?, 0.))?;
            }
        }
    }
    if cx.getattr("ENDS")?.is_truthy()? {
        for node in nodes.try_iter()? {
            let [x, y, tags, _] = fields(&node?)?;
            if tags
                .call_method1("get", ("highway",))?
                .eq("mini_roundabout")?
            {
                rows.append((x, y, 2., 0., 0., 0.))?;
            }
        }
    }
    if rows.is_empty() {
        return Ok(result);
    }
    let fast = PyModule::import(py, "fast")?;
    fast.call_method1("require", (612, "drive_marks"))?;
    let all = PySlice::full(py);
    let lines = PyList::empty(py);
    for r in &paved {
        let line = array64(&np, &r.get_item(2)?)?.get_item((&all, xy(py)?))?;
        lines.append(np.call_method1("ascontiguousarray", (line,))?)?;
    }
    let mut half = Vec::with_capacity(paved.len());
    for r in &paved {
        half.push(number(&r.get_item(1)?.getattr("width")?)? / 2.);
    }
    let rows = np.call_method1("array", (rows, np.getattr("float64")?))?;
    let is_disc = rows.get_item((&all, 2))?.rich_compare(2., CompareOp::Eq)?;
    for k in np.call_method1("flatnonzero", (is_disc,))?.try_iter()? {
        let k = k?;
        let mut narrowest = None;
        for (line, &width) in lines.iter().zip(&half) {
            let diff = line.sub(rows.get_item((&k, xy(py)?))?)?;
            let d = hypot(&dnp, &diff.getattr("T")?)?;
            let dist = number(&np.call_method1("min", (d,))?)?;
            if dist < 25. && narrowest.is_none_or(|best| width < best) {
                narrowest = Some(width);
            }
        }
        let limits = cx.getattr("MINI_R")?;
        let lo = limits.get_item(0)?.extract::<f64>()?;
        let radius = if let Some(width) = narrowest {
            let hi = limits.get_item(1)?.extract::<f64>()?;
            hi.min(lo.max(0.5 * width))
        } else {
            lo
        };
        rows.set_item((k, 3), radius)?;
    }
    let dirs = PyList::empty(py);
    for r in &paved {
        let spec = r.get_item(1)?;
        if spec.getattr("oneway")?.is_truthy()? {
            let dir = match spec.getattr("dir") {
                Ok(v) if v.is_truthy()? => py.get_type::<PyInt>().call1((v,))?,
                Ok(_) => 0i32.into_pyobject(py)?.into_any(),
                Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) => {
                    0i32.into_pyobject(py)?.into_any()
                }
                Err(e) => return Err(e),
            };
            dirs.append(dir)?;
        } else {
            dirs.append(0)?;
        }
    }
    let lanes = PyList::empty(py);
    for r in &paved {
        let spec = r.get_item(1)?;
        let count = spec.getattr("lanes")?;
        let count = if count.is_truthy()? {
            count
        } else {
            2i32.into_pyobject(py)?.into_any()
        };
        let ways = if spec.getattr("oneway")?.is_truthy()? {
            1
        } else {
            2
        };
        let n = py.get_type::<PyInt>().call1((count.floor_div(ways)?,))?;
        if n.gt(1)? {
            lanes.append(n)?;
        } else {
            lanes.append(1)?;
        }
    }
    let polygons = fast.getattr("_ef")?.getattr("drive_marks")?.call1((
        lines,
        half,
        dirs,
        lanes,
        np.call_method1("ascontiguousarray", (rows,))?,
        cx.getattr("MARK_REACH_M")?,
        left_hand.is_truthy()?,
        20,
    ))?;
    for poly in polygons.try_iter()? {
        let p = array64(&np, &poly?)?;
        if let Some(v) = draped(&p) {
            result.append(v)?;
            continue;
        }
        let zero = np.call_method1("zeros", (p.len()?,))?;
        result.append(np.getattr("c_")?.get_item((p, zero))?)?;
    }
    Ok(result)
}
