//! Assemble wear and surface plans in source order. Spots are emitted by
//! material only after every strip, including the optional v2 overlay.
use numpy::{PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PySlice, PyTuple},
    IntoPyObjectExt,
};

type Obj<'p> = Bound<'p, PyAny>;
type Ctx<'p> = Bound<'p, PyModule>;
type List<'p> = Bound<'p, PyList>;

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

// A matrix of road half-widths, lane geometry, traffic, condition, seed,
// visibility flags and seasonal cover. Keep the first row available before
// exclusion checks so callback exceptions occur in the same order.
struct Plans<'p> {
    pts: List<'p>,
    off: List<'p>,
    rows: List<'p>,
    excl: List<'p>,
}

fn prepare<'p>(
    cx: &Ctx<'p>,
    roads: &Obj<'p>,
    seen: &Obj<'p>,
    exclude: &Obj<'p>,
    aisles: &Obj<'p>,
    skip: &Obj<'p>,
    leaves: &Obj<'p>,
) -> PyResult<Option<Plans<'p>>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let rm = PyModule::import(py, intern!(py, "roads"))?;
    let to_float = py.get_type::<PyFloat>();
    let float = |v: &Obj<'p>| to_float.call1((v,));
    let pts = PyList::empty(py);
    let rows = PyList::empty(py);
    let off = PyList::new(py, [0])?;
    let excl = PyList::empty(py);
    let mut n = 0;
    let mut active = Vec::new();
    let all = PySlice::full(py);
    let xyz = py.get_type::<PySlice>().call1((3,))?;
    for item in roads.try_iter()? {
        let [fid, spec, line, _] = unpack(&item?)?;
        let p = np.call_method1(
            intern!(py, "asarray"),
            (line, np.getattr(intern!(py, "float64"))?),
        )?;
        pts.append(p.get_item((&all, &xyz))?)?;
        n += p.len()?;
        off.append(n)?;
        let hw = float(&spec.getattr(intern!(py, "width"))?)?.extract::<f64>()? / 2.;
        let (features, index) = if seen.contains(&fid)? {
            (
                seen.get_item(&fid)?.get_item(0)?,
                seen.get_item(&fid)?.get_item(1)?,
            )
        } else {
            (py.None().into_bound(py), 0.into_bound_py_any(py)?)
        };
        let driveway = !features.is_none()
            && rm
                .call_method1(intern!(py, "is_driveway"), (&features, &index, &spec))?
                .is_truthy()?;
        let paved = spec.getattr(intern!(py, "kind"))?.eq("paved")?
            && !skip.contains(&fid)?
            && !driveway
            && p.len()? >= 2;
        let (drive, lanes, offset) = if paved {
            let [w, l] = unpack(&rm.call_method1(intern!(py, "lane_layout"), (&spec,))?)?;
            (
                w,
                l,
                rm.call_method1(intern!(py, "driving_offset"), (&spec,))?,
            )
        } else {
            (
                (2. * hw).into_bound_py_any(py)?,
                1.into_bound_py_any(py)?,
                0.0.into_bound_py_any(py)?,
            )
        };
        let flag = |v: bool| (v as u8 as f64).into_bound_py_any(py);
        let amount = |side: i32| -> PyResult<Obj<'p>> {
            if !leaves.is_truthy()? {
                return 0.0.into_bound_py_any(py);
            }
            float(&leaves.call_method1(intern!(py, "get"), ((&fid, side), 0.0))?)
        };
        let row = PyTuple::new(
            py,
            [
                hw.into_bound_py_any(py)?,
                float(&drive)?,
                float(&offset)?,
                float(&lanes)?,
                flag(spec.getattr(intern!(py, "oneway"))?.is_truthy()?)?,
                float(
                    &cx.getattr(intern!(py, "CLASS_CODE"))?
                        .call_method1(intern!(py, "get"), (spec.getattr(intern!(py, "cls"))?, 7))?,
                )?,
                float(
                    &spec
                        .getattr(intern!(py, "surf"))?
                        .rich_compare("concrete", pyo3::basic::CompareOp::Eq)?,
                )?,
                flag(spec.getattr(intern!(py, "urban"))?.is_truthy()?)?,
                cx.call_method1(intern!(py, "_condition"), (features, index))?,
                float(&cx.call_method1(intern!(py, "_seed"), (&fid,))?)?,
                flag(paved)?,
                flag(aisles.contains(&fid)?)?,
                hw.into_bound_py_any(py)?
                    .add(cx.getattr(intern!(py, "CUT_MARGIN"))?)?,
                amount(1)?,
                amount(-1)?,
            ],
        )?;
        rows.append(row)?;
        active.push(paved);
    }
    if !active.iter().any(|&a| a) {
        return Ok(None);
    }
    if !exclude.is_none() {
        // Use NumPy reductions for identical empty-axis errors. Compare the
        // float64 extents in Rust to avoid dispatch per candidate road pair.
        let mut bounds = Vec::with_capacity(pts.len());
        for line in pts.iter() {
            let edge = |i: i32, key: &str| -> PyResult<f64> {
                line.get_item((&all, i))?.call_method0(key)?.extract()
            };
            bounds.push([
                edge(0, "min")?,
                edge(1, "min")?,
                edge(0, "max")?,
                edge(1, "max")?,
            ]);
        }
        let ids = PyList::empty(py);
        for r in roads.try_iter()? {
            ids.append(r?.get_item(0)?)?;
        }
        for (i, a) in bounds.iter().enumerate() {
            if !active[i] {
                continue;
            }
            for (j, b) in bounds.iter().enumerate() {
                if i != j
                    && a[0] <= b[2] + 20.
                    && b[0] <= a[2] + 20.
                    && a[1] <= b[3] + 20.
                    && b[1] <= a[3] + 20.
                    && exclude
                        .call1((ids.get_item(i)?, ids.get_item(j)?))?
                        .is_truthy()?
                {
                    excl.append((i, j))?;
                }
            }
        }
    }
    Ok(Some(Plans {
        pts,
        off,
        rows,
        excl,
    }))
}

#[allow(clippy::too_many_arguments)]
fn plan<'p>(
    cx: &Ctx<'p>,
    name: &str,
    pts: &Obj<'p>,
    off: &Obj<'p>,
    rows: &Obj<'p>,
    excl: &Obj<'p>,
    bounds: &Obj<'p>,
    tier: &Obj<'p>,
) -> PyResult<[Obj<'p>; 3]> {
    let py = cx.py();
    let kernel = PyModule::import(py, intern!(py, "fast"))?
        .getattr("_ef")?
        .getattr(name)?;
    let np = cx.getattr(intern!(py, "np"))?;
    let array =
        |v: &Obj<'p>, dt: &str| np.call_method1(intern!(py, "asarray"), (v, np.getattr(dt)?));
    let contiguous = |v: Obj<'p>| np.call_method1(intern!(py, "ascontiguousarray"), (v,));
    let args = (
        contiguous(np.call_method1(intern!(py, "concatenate"), (pts,))?)?,
        array(off, "int64")?,
        contiguous(array(rows, "float64")?.call_method1("reshape", (-1, cx.getattr("NA")?))?)?,
        array(excl, "int64")?.call_method1("reshape", (-1, 2))?,
        array(bounds, "float64")?.get_item(py.get_type::<PySlice>().call1((4,))?)?,
        py.get_type::<PyInt>().call1((tier,))?,
    );
    let result = if name == "surface_plan" {
        let kw = PyDict::new(py);
        kw.set_item("fit_to_road", true)?;
        kernel.call(args, Some(&kw))?
    } else {
        kernel.call1(args)?
    };
    unpack(&result)
}

// A native float64 plan only needs the first three columns. Use the
// multiply / nearest-even / divide steps of np.round(q[:, :3], 3) without
// allocating a rounded array per short strip. Keep NumPy's own handling for
// other dtypes and non-finite or overflowing values.
fn nodes<'p>(cx: &Ctx<'p>, q: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = q.py();
    if let Ok(array) = q.cast_exact::<PyArray2<f64>>() {
        if array.shape()[1] >= 3 {
            let storage = array.try_readonly()?;
            let coords = storage.as_array();
            let out = PyList::empty(py);
            let mut complete = true;
            for p in coords.outer_iter() {
                let xyz = [p[0] * 1000., p[1] * 1000., p[2] * 1000.];
                if xyz.iter().any(|v| !v.is_finite()) {
                    complete = false;
                    break;
                }
                out.append(PyList::new(py, xyz.map(|v| v.round_ties_even() / 1000.))?)?;
            }
            if complete {
                return Ok(out.into_any());
            }
        }
    }
    let sub = q.get_item((PySlice::full(py), py.get_type::<PySlice>().call1((3,))?))?;
    cx.getattr(intern!(py, "np"))?
        .call_method1(intern!(py, "round"), (sub, 3))?
        .call_method0(intern!(py, "tolist"))
}

fn style<'p>(look: &Obj<'p>) -> PyResult<Bound<'p, PyDict>> {
    let py = look.py();
    let ch = PyDict::new(py);
    for key in [intern!(py, "m"), intern!(py, "p"), intern!(py, "layer")] {
        ch.set_item(key, look.get_item(key)?)?;
    }
    ch.set_item(intern!(py, "wear"), 1)?;
    Ok(ch)
}

type Spots<'p> = Bound<'p, PyDict>;
fn atlas<'p>(
    cx: &Ctx<'p>,
    spots: &Spots<'p>,
    kind: &Obj<'p>,
    cell: &Obj<'p>,
    q: &Obj<'p>,
) -> PyResult<()> {
    let py = cx.py();
    let cells = cx.getattr(intern!(py, "CELLS"))?.get_item(kind)?;
    let mut index = py.get_type::<PyInt>().call1((cell,))?;
    if index.lt(0)? {
        index = 0.into_bound_py_any(py)?;
    }
    let [u0, v0, u1, v1] = unpack(&cells.get_item(index.rem(cells.len()?)?)?)?;
    let entry = match spots.get_item(kind)? {
        Some(v) => v,
        None => {
            let value = (PyList::empty(py), PyList::empty(py)).into_bound_py_any(py)?;
            spots.set_item(kind, &value)?;
            value
        }
    };
    entry
        .get_item(0)?
        .call_method1(intern!(py, "extend"), (nodes(cx, q)?,))?;
    let uv = entry.get_item(1)?;
    let uv = uv.cast_exact::<PyList>()?;
    for row in [[&u0, &v1], [&u1, &v1], [&u1, &v0], [&u0, &v0]] {
        uv.append(PyList::new(py, row)?)?;
    }
    Ok(())
}

fn chunks<'p>(
    cx: &Ctx<'p>,
    [p, o, a]: [Obj<'p>; 3],
    spots: Option<&Spots<'p>>,
) -> PyResult<List<'p>> {
    let py = cx.py();
    let out = PyList::empty(py);
    let slice = py.get_type::<PySlice>();
    let round = PyModule::import(py, intern!(py, "builtins"))?.getattr(intern!(py, "round"))?;
    let rounded = |v: &Obj<'p>, n: i32| round.call1((py.get_type::<PyFloat>().call1((v,))?, n));
    for i in 0..a.len()? {
        let attrs = a.get_item(i)?;
        let ([k, width, tl, slen, cell], fend) = if spots.is_some() {
            (unpack(&attrs)?, None)
        } else {
            let [k, w, t, s, c, f] = unpack(&attrs)?;
            ([k, w, t, s, c], Some(f))
        };
        let kind = py.get_type::<PyInt>().call1((k,))?;
        let look = if spots.is_some() {
            if (cx.getattr(intern!(py, "STRIP_KINDS"))?.contains(&kind)?
                && !cx.getattr(intern!(py, "STRIPS_ON"))?.is_truthy()?)
                || (cx.getattr(intern!(py, "SURFACE_V2"))?.is_truthy()?
                    && cx.getattr(intern!(py, "V2_REPLACES"))?.contains(&kind)?)
            {
                continue;
            }
            cx.getattr(intern!(py, "LOOKS"))?.get_item(&kind)?
        } else {
            let look = cx
                .getattr(intern!(py, "LOOKS_V2"))?
                .call_method1(intern!(py, "get"), (&kind,))?;
            if look.is_truthy()? {
                look
            } else {
                cx.getattr(intern!(py, "LOOKS"))?.get_item(&kind)?
            }
        };
        let q = p.get_item(slice.call1((o.get_item(i)?, o.get_item(i + 1)?))?)?;
        if let Some(spots) = spots {
            if cx.getattr(intern!(py, "CELLS"))?.contains(&kind)? {
                atlas(cx, spots, &kind, &cell, &q)?;
                continue;
            }
        }
        let ch = style(&look)?;
        ch.set_item(intern!(py, "w"), rounded(&width, 2)?)?;
        ch.set_item(intern!(py, "tl"), rounded(&tl, 2)?)?;
        ch.set_item(intern!(py, "n"), nodes(cx, &q)?)?;
        if look
            .call_method1(intern!(py, "get"), (intern!(py, "fade"),))?
            .is_truthy()?
            && slen.gt(0)?
        {
            ch.set_item(intern!(py, "s0"), rounded(&q.get_item((0, 3))?, 3)?)?;
            ch.set_item(intern!(py, "s1"), rounded(&q.get_item((-1, 3))?, 3)?)?;
            ch.set_item(intern!(py, "slen"), rounded(&slen, 3)?)?;
            ch.set_item(intern!(py, "fends"), PyList::new(py, [1, 1])?)?;
            if let Some(f) = fend {
                ch.set_item(intern!(py, "fend_m"), rounded(&f, 2)?)?;
            }
            let feather = intern!(py, "feather");
            if look.contains(feather)? {
                ch.set_item(feather, look.get_item(feather)?)?;
            }
        }
        out.append(ch)?;
    }
    Ok(out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn rw_tile_chunks<'p>(
    cx: &Ctx<'p>,
    roads: &Obj<'p>,
    seen: &Obj<'p>,
    bounds: &Obj<'p>,
    tier: &Obj<'p>,
    exclude: &Obj<'p>,
    aisles: &Obj<'p>,
    skip: &Obj<'p>,
    leaves: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = cx.py();
    if tier.le(0)? || !roads.is_truthy()? {
        return Ok(PyList::empty(py));
    }
    let fast = PyModule::import(py, intern!(py, "fast"))?;
    PyModule::import(py, intern!(py, "roads"))?;
    fast.call_method1("require", (202, "wear_plan"))?;
    let Some(Plans {
        pts,
        off,
        rows,
        excl,
    }) = prepare(cx, roads, seen, exclude, aisles, skip, leaves)?
    else {
        return Ok(PyList::empty(py));
    };
    let products = plan(cx, "wear_plan", &pts, &off, &rows, &excl, bounds, tier)?;
    let spots = PyDict::new(py);
    let out = chunks(cx, products, Some(&spots))?;
    if cx.getattr(intern!(py, "SURFACE_V2"))?.is_truthy()? {
        let surface = cx.call_method1(
            intern!(py, "surface_chunks"),
            (pts, off, rows, excl, bounds, tier),
        )?;
        out.call_method1(intern!(py, "extend"), (surface,))?;
    }
    let kinds = spots.keys();
    kinds.sort()?;
    for kind in kinds.iter() {
        let look = cx.getattr(intern!(py, "LOOKS"))?.get_item(&kind)?;
        let ch = style(&look)?;
        ch.set_item("w", 0.)?;
        ch.set_item("tl", 1.)?;
        ch.set_item("n", PyList::empty(py))?;
        let entry = spots.as_any().get_item(&kind)?;
        ch.set_item("poly", entry.get_item(0)?)?;
        ch.set_item("uvq", entry.get_item(1)?)?;
        ch.set_item("quads", 1)?;
        out.append(ch)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn rw_surface_chunks<'p>(
    cx: &Ctx<'p>,
    pts: &Obj<'p>,
    off: &Obj<'p>,
    rows: &Obj<'p>,
    excl: &Obj<'p>,
    bounds: &Obj<'p>,
    tier: &Obj<'p>,
) -> PyResult<List<'p>> {
    PyModule::import(cx.py(), "fast")?.call_method1("require", (570, "surface_plan"))?;
    chunks(
        cx,
        plan(cx, "surface_plan", pts, off, rows, excl, bounds, tier)?,
        None,
    )
}
