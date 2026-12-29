//! Raceways enclosed by a facility boundary must be drawn without that boundary.
use super::core::unpack;
use numpy::{PyArray2, PyArrayMethods, PyUntypedArray, PyUntypedArrayMethods};
use pyo3::{
    prelude::*,
    types::{PyList, PySet, PyString, PyTuple},
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

// The projection used by dnp.vecdot has two products and one addition. Keep the
// division (including the lower bound for coincident vertices), then project
// and subtract in that order. No pairwise arrays or contracted multiply-adds.
fn minimum(points: &[f64], line: &[f64]) -> f64 {
    let mut best = f64::INFINITY;
    for edge in line.windows(4).step_by(2) {
        let (x, y) = (edge[0], edge[1]);
        let (dx, dy) = (edge[2] - x, edge[3] - y);
        let denom = (dx * dx + dy * dy).max(1e-12);
        for p in points.chunks_exact(2) {
            let t = (((p[0] - x) * dx + (p[1] - y) * dy) / denom).clamp(0., 1.);
            let ex = p[0] - (x + t * dx);
            let ey = p[1] - (y + t * dy);
            best = best.min(ex * ex + ey * ey);
        }
    }
    // Sqrt is monotone on these finite, nonnegative squared distances.
    best.sqrt()
}

// The normal contiguous inputs are borrowed without copies. A strided view
// needs at most a linear copy of the input, never a point-by-segment matrix.
fn coordinates<'py>(a: &Obj<'py>, min_rows: usize) -> PyResult<Option<Bound<'py, PyArray2<f64>>>> {
    if a.cast_exact::<PyUntypedArray>().is_err() {
        return Ok(None);
    }
    let Ok(v) = a.cast::<PyArray2<f64>>() else {
        return Ok(None);
    };
    if v.shape()[0] < min_rows || v.shape()[1] != 2 {
        return Ok(None);
    }
    if v.is_c_contiguous() && v.is_aligned() {
        return Ok(Some(v.clone()));
    }
    Ok(Some(a.call_method0("copy")?.cast_into::<PyArray2<f64>>()?))
}

// Preserve NumPy's error and warning behavior on extreme exponents and
// nonfinite values. Projected lon/lat coordinates are well within this range.
fn metric(points: &Bound<'_, PyArray2<f64>>, line: &Bound<'_, PyArray2<f64>>) -> Option<f64> {
    let p = points.try_readonly().ok()?;
    let l = line.try_readonly().ok()?;
    let p = p.as_slice().ok()?;
    let l = l.as_slice().ok()?;
    if !p
        .iter()
        .chain(l)
        .all(|&x| x == 0. || (1e-24..=1e24).contains(&x.abs()))
    {
        return None;
    }
    Some(minimum(p, l))
}

fn hypot<'py>(cx: &Module<'py>, xy: &Obj<'py>) -> PyResult<Obj<'py>> {
    let args = PyTuple::new(cx.py(), xy.try_iter()?.collect::<PyResult<Vec<_>>>()?)?;
    cx.getattr("dnp")?.call_method1("hypot", args)
}

// For other dtypes use the operators of the arrays themselves. This also
// preserves indexing, broadcasting and reduction errors on malformed inputs.
// Splitting a ufunc into blocks would repeat or reorder its warnings.
fn array_distance<'py>(cx: &Module<'py>, pts: &Obj<'py>, line: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let slice = py.import("builtins")?.getattr("slice")?;
    let a = line.get_item(slice.call1((-1,))?)?;
    let b = line.get_item(slice.call1((1, py.None()))?)?;
    let np = cx.getattr("np")?;
    if a.len()? == 0 {
        let xy = pts.sub(line.get_item(0)?)?.getattr("T")?;
        return np.call_method1("min", (hypot(cx, &xy)?,));
    }
    let ab = b.sub(&a)?;
    let all = slice.call1((py.None(),))?;
    let pa = pts
        .get_item((&all, py.None(), &all))?
        .sub(a.get_item(py.None())?)?;
    let dot = cx.getattr("dnp")?.call_method1("vecdot", (pa, &ab))?;
    let length = ab.mul(&ab)?.call_method1("sum", (1,))?;
    let projection = dot.div(np.call_method1("maximum", (length, 1e-12))?)?;
    let t = np.call_method1("clip", (projection, 0, 1))?;
    let p = pts.get_item((&all, py.None(), &all))?;
    let delta = t
        .get_item((py.Ellipsis(), py.None()))?
        .mul(ab.get_item(py.None())?)?;
    let d = p.sub(a.get_item(py.None())?.add(delta)?)?;
    let sq = d.mul(&d)?.call_method1("sum", (-1,))?;
    np.call_method1("sqrt", (sq,))?.call_method0("min")
}

#[pyfunction]
pub(super) fn ot_seg_dist<'py>(
    cx: &Module<'py>,
    pts: &Obj<'py>,
    line: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    // Initialize rust-numpy before inspecting either input.
    numpy::npyffi::is_numpy_2(py);
    if let (Some(p), Some(l)) = (coordinates(pts, 1)?, coordinates(line, 2)?) {
        if let Some(distance) = metric(&p, &l) {
            return distance.into_bound_py_any(py);
        }
    }
    py.import("builtins")?
        .call_method1("float", (array_distance(cx, pts, line)?,))
}

#[pyfunction]
pub(super) fn ot_maybe_outline<'py>(cx: &Module<'py>, r: &Obj<'py>) -> PyResult<bool> {
    for name in ["osm_surface", "width", "lanes", "osm_oneway"] {
        let index = cx
            .getattr("_ROW_VAL")?
            .add(cx.getattr("_NAMES")?.call_method1("index", (name,))?)?;
        if !r.get_item(index)?.is_none() {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn ot_is_outline<'py>(
    cx: &Module<'py>,
    ring: &Obj<'py>,
    others: &Obj<'py>,
) -> PyResult<bool> {
    let py = cx.py();
    let path = py.import("polygon")?.getattr("Path")?;
    let np = cx.getattr("np")?;
    let f64 = np.getattr("float64")?;
    let ring = np.call_method1("asarray", (ring, &f64))?;
    if ring.len()? < 4 {
        return Ok(false);
    }
    let builtins = py.import("builtins")?;
    let all = builtins.call_method1("slice", (py.None(),))?;
    let mean = ring.get_item((all, 1))?.call_method0("mean")?;
    let radians = np.call_method1("radians", (builtins.call_method1("float", (mean,))?,))?;
    let kx = 111320.0
        .into_bound_py_any(py)?
        .mul(cx.getattr("dnp")?.call_method1("cos", (radians,))?)?;
    let scale = np.call_method1(
        "array",
        (PyList::new(py, [kx, 110540.0.into_bound_py_any(py)?])?,),
    )?;
    let r = ring.sub(ring.get_item(0)?)?.mul(&scale)?;
    let ends = r.get_item(-1)?.sub(r.get_item(0)?)?;
    if hypot(cx, &ends)?.gt(cx.getattr("OUTLINE_CLOSED_M")?)? {
        return Ok(false);
    }
    let poly = path.call1((&r,))?;
    let mut enclosed = false;
    for other in others.try_iter()? {
        let p = np
            .call_method1("asarray", (other?, &f64))?
            .sub(ring.get_item(0)?)?
            .mul(&scale)?;
        if p.len()? == 0 {
            continue;
        }
        let forward = cx.call_method1("_seg_dist", (&p, &r))?;
        let reverse = cx.call_method1("_seg_dist", (&r, &p))?;
        if builtins
            .call_method1("min", (forward, reverse))?
            .le(cx.getattr("OUTLINE_CLEAR_M")?)?
        {
            return Ok(false);
        }
        // A later line can still join the boundary even after one is enclosed.
        if !enclosed {
            let mask = poly.call_method1("contains_points", (p,))?;
            enclosed = np.call_method1("all", (mask,))?.is_truthy()?;
        }
    }
    Ok(enclosed)
}

#[pyfunction]
pub(super) fn ot_tags_and_ways<'py>(
    cx: &Module<'py>,
    rows: &Obj<'py>,
    extra: &Obj<'py>,
    inside: &Obj<'py>,
    lines: &Obj<'py>,
) -> PyResult<(Obj<'py>, Bound<'py, PyList>)> {
    let py = cx.py();
    let tags = cx.call_method1("_tags_of", (rows,))?;
    let outlines = PySet::empty(py)?;
    for item in inside.call_method0("items")?.try_iter()? {
        let [f, ins] = unpack(&item?)?;
        if !lines.contains(&f)? {
            continue;
        }
        let ring = lines.get_item(&f)?.get_item("coords")?;
        let inner = PyList::empty(py);
        for g in ins.try_iter()? {
            let g = g?;
            if lines.contains(&g)? {
                inner.append(lines.get_item(g)?.get_item("coords")?)?;
            }
        }
        if cx.call_method1("is_outline", (ring, inner))?.is_truthy()? {
            outlines.add(f)?;
        }
    }
    if !outlines.is_empty() {
        let ids = PyList::empty(py);
        let sorted = py
            .import("builtins")?
            .call_method1("sorted", (&outlines,))?;
        for f in sorted.try_iter()? {
            ids.append(lines.get_item(f?)?.call_method1("get", ("id",))?.str()?)?;
        }
        let text = PyString::new(py, ", ").call_method1("join", (ids,))?;
        cx.getattr("log")?.call_method1(
            "info",
            (
                "osmtags: %d raceway(s) taken for a facility's outline, not drawn: %s",
                outlines.len(),
                text,
            ),
        )?;
    }
    let ways = PyList::empty(py);
    for f in extra.try_iter()? {
        let f = f?;
        if lines.contains(&f)? && !outlines.contains(&f)? {
            ways.append(lines.get_item(f)?)?;
        }
    }
    Ok((tags, ways))
}
