//! Road wear metadata and a single WorldCover query for both sides of every road.
use numpy::{PyArray1, PyArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBytes, PyDict, PyFloat, PyInt, PyList, PySet, PySlice, PyTuple},
};

type Obj<'a> = Bound<'a, PyAny>;
type Ctx<'a> = Bound<'a, PyModule>;

#[pyfunction]
pub(super) fn rw_seed<'py>(cx: &Ctx<'py>, fid: &Obj<'py>) -> PyResult<u32> {
    let py = cx.py();
    let hash = cx
        .getattr(intern!(py, "hashlib"))?
        .getattr(intern!(py, "blake2s"))?;
    let bytes = fid.str()?.call_method0(intern!(py, "encode"))?;
    let kw = PyDict::new(py);
    kw.set_item(intern!(py, "digest_size"), 4)?;
    let digest = hash
        .call((bytes,), Some(&kw))?
        .call_method0(intern!(py, "digest"))?;
    let bytes = digest.cast::<PyBytes>()?.as_bytes();
    Ok(u32::from_le_bytes(bytes.try_into().map_err(|_| {
        PyValueError::new_err("invalid road seed digest length")
    })?))
}

#[pyfunction]
pub(super) fn rw_condition<'py>(
    cx: &Ctx<'py>,
    feats: &Obj<'py>,
    i: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if !feats.is_none() {
        let col = feats
            .getattr(intern!(py, "attrs"))?
            .call_method1(intern!(py, "get"), (intern!(py, "osm_smoothness"),))?;
        if !col.is_none() {
            let smooth = cx.getattr(intern!(py, "SMOOTHNESS"))?;
            let key = col
                .get_item(i)?
                .str()?
                .call_method0(intern!(py, "strip"))?
                .call_method0(intern!(py, "lower"))?;
            return smooth.call_method1(intern!(py, "get"), (key, -1.0));
        }
    }
    Ok(PyFloat::new(py, -1.0).into_any())
}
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

/// The samples of one road side: road id, side (1 left, -1 right), whether grass may grow there, how many.
type Span<'py> = (Obj<'py>, i32, bool, usize);

#[derive(Default)]
struct Counts {
    vegetation: usize,
    trees: usize,
    total: usize,
    grassy: bool,
}

// WorldCover supplies one byte per sample. Read those bytes directly, without
// allocating two boolean arrays and two lists of pointers on the Python heap.
fn classify(
    bytes: &Obj<'_>,
    vegetation: &Obj<'_>,
    tree: &Obj<'_>,
    spans: &[Span<'_>],
) -> Option<Vec<Counts>> {
    let arr = bytes.cast_exact::<PyArray1<u8>>().ok()?;
    let mut lut = [false; 256];
    for v in vegetation.cast_exact::<PyTuple>().ok()?.iter() {
        lut[v.cast_exact::<PyInt>().ok()?.extract::<u8>().ok()? as usize] = true;
    }
    let tree = tree.cast_exact::<PyInt>().ok()?.extract::<u8>().ok()?;
    let guard = arr.try_readonly().ok()?;
    let mut data = guard.as_slice().ok()?;
    let mut out = Vec::with_capacity(spans.len());
    for span in spans {
        if data.is_empty() {
            break;
        }
        let (points, rest) = data.split_at(span.3.min(data.len()));
        let mut count = Counts {
            total: points.len(),
            grassy: span.2,
            ..Counts::default()
        };
        for &c in points {
            count.vegetation += usize::from(lut[c as usize]);
            count.trees += usize::from(c == tree);
        }
        out.push(count);
        data = rest;
    }
    Some(out)
}

// Keep NumPy's dtype coercions, shapes and exceptions for non-byte providers.
fn other_classes(
    np: &Obj<'_>,
    classes: &Obj<'_>,
    vegetation: &Obj<'_>,
    tree: &Obj<'_>,
    spans: &[Span<'_>],
) -> PyResult<Vec<Counts>> {
    let py = np.py();
    let veg = np
        .call_method1("isin", (classes, vegetation))?
        .call_method0("tolist")?;
    let trees = classes
        .rich_compare(tree, CompareOp::Eq)?
        .call_method0("tolist")?;
    let mut points = veg.try_iter()?.zip(trees.try_iter()?);
    let mut out = Vec::with_capacity(spans.len());
    for span in spans {
        let mut count = Counts {
            grassy: span.2,
            ..Counts::default()
        };
        for (v, t) in points.by_ref().take(span.3) {
            let (v, t) = (v?, t?);
            count.vegetation = PyInt::new(py, count.vegetation).add(v)?.extract()?;
            count.trees = PyInt::new(py, count.trees).add(t)?.extract()?;
            count.total += 1;
        }
        out.push(count);
    }
    Ok(out)
}

/// (spans, lat, lon) of the points beside the roads whose land cover rw_verges reads, None for none.
#[pyfunction]
pub(super) fn rw_verge_points<'py>(
    cx: &Ctx<'py>,
    frame: &Obj<'py>,
    roads: &Obj<'py>,
    has_sidewalks: &Obj<'py>,
    fall: &Obj<'py>,
) -> PyResult<Option<(Vec<Span<'py>>, Obj<'py>, Obj<'py>)>> {
    let py = cx.py();
    let roadsmod = PyModule::import(py, intern!(py, "roads"))?;
    let np = cx.getattr(intern!(py, "np"))?;
    let xs = PyList::empty(py);
    let ys = PyList::empty(py);
    let mut spans: Vec<Span<'py>> = Vec::new();
    let all = PySlice::full(py);
    let xyz = py.get_type::<PySlice>().call1((3,))?;
    for road in roads.try_iter()? {
        let [fid, spec, pts, _] = unpack(&road?)?;
        if spec
            .getattr(intern!(py, "kind"))?
            .ne(intern!(py, "paved"))?
            || pts.len()? < 2
        {
            continue;
        }
        let grassy = !spec.getattr(intern!(py, "urban"))?.is_truthy()?
            && cx
                .getattr(intern!(py, "GRASS_ROADS"))?
                .contains(spec.getattr(intern!(py, "cls"))?)?
            && !has_sidewalks.call1((&spec,))?.is_truthy()?;
        if !grassy && fall.le(0.0)? {
            continue;
        }
        let p = np
            .call_method1(
                intern!(py, "asarray"),
                (&pts, np.getattr(intern!(py, "float64"))?),
            )?
            .get_item((&all, &xyz))?;
        let line = roadsmod.call_method1(
            intern!(py, "densify"),
            (p, cx.getattr(intern!(py, "GRASS_STEP_M"))?),
        )?;
        for side in [1, -1] {
            let width = py
                .get_type::<PyFloat>()
                .call1((spec.getattr(intern!(py, "width"))?,))?;
            let distance = PyInt::new(py, side).mul(
                width
                    .div(2)?
                    .add(cx.getattr(intern!(py, "GRASS_SIDE_M"))?)?,
            )?;
            let q = roadsmod.call_method1(intern!(py, "offset_polyline"), (&line, distance))?;
            xs.append(q.get_item((&all, 0))?)?;
            ys.append(q.get_item((&all, 1))?)?;
            let len = q.len()?;
            if len > 0 {
                spans.push((fid.clone(), side, grassy, len));
            }
        }
    }
    if spans.is_empty() {
        return Ok(None);
    }
    let x = np.call_method1("concatenate", (xs,))?;
    let y = np.call_method1("concatenate", (ys,))?;
    let [lat, lon, _] = unpack(&frame.call_method1("enu_to_geodetic", (x, y, 0.0))?)?;
    Ok(Some((spans, lat, lon)))
}

/// (grass, leaves) of rw_verge_points' spans, classes their WorldCover classes (the caller asks for them: they may
/// wait for a download, and no Rust frame may be on that thread then).
#[pyfunction]
pub(super) fn rw_verges<'py>(
    cx: &Ctx<'py>,
    spans: Vec<Span<'py>>,
    classes: &Obj<'py>,
    fall: &Obj<'py>,
) -> PyResult<(Bound<'py, PySet>, Bound<'py, PyDict>)> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let grass = PySet::empty(py)?;
    let leaves = PyDict::new(py);
    let veg = cx.getattr("GRASS_CLASSES")?;
    let tree = cx.getattr("TREE_CLASS")?;
    let groups = match classify(classes, &veg, &tree, &spans) {
        Some(c) => c,
        None => other_classes(&np, classes, &veg, &tree, &spans)?,
    };
    // Multiple centre lines may have the same id. The counts are cumulative,
    // eligibility comes from the last segment, and leaf order from the first.
    let index = PyDict::new(py);
    let mut totals: Vec<Counts> = Vec::with_capacity(groups.len());
    for (s, count) in spans.into_iter().zip(groups) {
        if count.total == 0 {
            continue;
        }
        let key = (s.0, s.1);
        if let Some(i) = index.get_item(&key)? {
            let a = &mut totals[i.extract::<usize>()?];
            a.vegetation += count.vegetation;
            a.trees += count.trees;
            a.total += count.total;
            a.grassy = count.grassy;
        } else {
            index.set_item(key, totals.len())?;
            totals.push(count);
        }
    }
    for ((key, _), c) in index.iter().zip(&totals) {
        if c.grassy
            && PyInt::new(py, c.vegetation).ge(cx.getattr("GRASS_SHARE")?.mul(c.total)?)?
        {
            grass.add(key)?;
        }
    }
    for ((key, _), c) in index.iter().zip(&totals) {
        if fall.gt(0.)? && c.trees > 0 {
            leaves.set_item(key, fall.mul(c.trees)?.div(c.total)?)?;
        }
    }
    Ok((grass, leaves))
}
