//! Parking polygons, elevation queries and road tile assembly.
use pyo3::{
    exceptions::{PyAttributeError, PyException, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyCFunction, PyDict, PyList, PySet, PySlice, PyString, PyTuple},
    IntoPyObjectExt,
};
type Obj<'p> = Bound<'p, PyAny>;
type Ctx<'p> = Bound<'p, PyModule>;
type List<'p> = Bound<'p, PyList>;

// Coordinate transforms return three values. Honor iterator results, and
// preserve unpacking errors even though only the first two axes are used.
fn unpack<'p>(v: &Obj<'p>) -> PyResult<Bound<'p, pyo3::types::PyIterator>> {
    match v.try_iter() {
        Err(e)
            if e.is_instance_of::<PyTypeError>(v.py())
                && !v.hasattr("__iter__")?
                && !v.hasattr("__getitem__")? =>
        {
            Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                v.get_type().name()?
            )))
        }
        other => other,
    }
}
fn axes<'p>(v: &Obj<'p>) -> PyResult<[Obj<'p>; 2]> {
    if let Ok(values) = v.cast_exact::<PyTuple>() {
        if values.len() == 3 {
            return Ok([values.get_item(0)?, values.get_item(1)?]);
        }
    }
    let mut it = unpack(v)?;
    let mut next = |n| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 3, got {n})"))
        })
    };
    let coords = [next(0)?, next(1)?];
    next(2)?;
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        ));
    }
    Ok(coords)
}

fn xy(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.get_type::<PySlice>().call1((2,))
}
fn array<'p>(np: &Obj<'p>, input: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = np.py();
    np.call_method1(
        intern!(py, "asarray"),
        (input, np.getattr(intern!(py, "float64"))?),
    )
}

#[pyfunction]
pub(super) fn pk_lot_unpaved<'p>(cx: &Ctx<'p>, feats: &Obj<'p>, i: &Obj<'p>) -> PyResult<bool> {
    let py = cx.py();
    let surf = feats
        .getattr(intern!(py, "attrs"))?
        .call_method1(intern!(py, "get"), (intern!(py, "surface"),))?;
    if surf.is_none() {
        return Ok(false);
    }
    let value = surf.get_item(i)?;
    let word = if value.is_truthy()? {
        value.str()?
    } else {
        intern!(py, "").clone()
    };
    cx.getattr(intern!(py, "LOT_UNPAVED"))?.contains(
        word.call_method0(intern!(py, "strip"))?
            .call_method0(intern!(py, "lower"))?,
    )
}

#[pyfunction]
pub(super) fn pk_lot_rings<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    features: &Obj<'p>,
    paved_only: &Obj<'p>,
    bay_rings: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let out = PyList::empty(py);
    let seen = PySet::empty(py)?;
    let all = PySlice::full(py);
    for f in features.try_iter()? {
        let f = f?;
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        let cls = f
            .getattr(intern!(py, "attrs"))?
            .call_method1(intern!(py, "get"), (intern!(py, "class"),))?;
        if cls.is_none() {
            continue;
        }
        let classes = cls.call_method1("astype", (py.get_type::<PyString>(),))?;
        let accepted = py
            .get_type::<PyList>()
            .call1((cx.getattr("LOT_CLASSES")?,))?;
        let mask = np.call_method1("isin", (classes, accepted))?.bitand(
            f.getattr("kind")?
                .rich_compare(3, pyo3::basic::CompareOp::Eq)?,
        )?;
        for index in np.call_method1("flatnonzero", (mask,))?.try_iter()? {
            let i = index?;
            if paved_only.is_truthy()?
                && cx
                    .call_method1(intern!(py, "lot_unpaved"), (&f, &i))?
                    .is_truthy()?
            {
                continue;
            }
            let mut dest = out.as_any();
            if !bay_rings.is_none() {
                let front = PyModule::import(py, intern!(py, "streetfront"))?;
                let street = PyModule::import(py, intern!(py, "streetparking"))?;
                let tags = front.call_method1("tags_of", (&f, &i))?;
                if !street.call_method1("bay_kind", (&f, &i, tags))?.is_none() {
                    dest = bay_rings;
                }
            }
            let fid = f.getattr(intern!(py, "ids"))?.get_item(&i)?;
            if seen.contains(&fid)? {
                continue;
            }
            seen.add(fid)?;
            for part in f.call_method1(intern!(py, "parts"), (&i,))?.try_iter()? {
                let part = part?;
                if !part.is_truthy()? || part.get_item(0)?.len()? < 3 {
                    continue;
                }
                let ll = array(&np, &part.get_item(0)?)?;
                let enu = frame.call_method1(
                    intern!(py, "geodetic_to_enu"),
                    (ll.get_item((&all, 1))?, ll.get_item((&all, 0))?, 0.),
                )?;
                let pair = PyList::new(py, axes(&enu)?)?;
                let ring = np.call_method1("stack", (pair, 1))?;
                dest.call_method1(intern!(py, "append"), (ring,))?;
            }
        }
    }
    Ok(out)
}

fn elevation<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    elev: &Obj<'p>,
    paint: bool,
) -> PyResult<Bound<'p, PyCFunction>> {
    let (frame, elev, ctx) = (
        frame.clone().unbind(),
        elev.clone().unbind(),
        cx.clone().unbind(),
    );
    PyCFunction::new_closure(
        cx.py(),
        Some(c"z_at"),
        None,
        move |args: &Bound<'_, PyTuple>, kw: Option<&Bound<'_, PyDict>>| -> PyResult<Py<PyAny>> {
            let py = args.py();
            let frame = frame.bind(py);
            let np = ctx.bind(py).getattr(intern!(py, "np"))?;
            let coord = |i, k| -> PyResult<Obj<'_>> {
                let p = if args.len() > i {
                    args.get_item(i)?
                } else if let Some(kw) = kw {
                    kw.as_any().get_item(k)?
                } else {
                    args.get_item(i)?
                };
                if paint {
                    array(&np, &p)
                } else {
                    Ok(p)
                }
            };
            let ll = frame.call_method1(
                intern!(py, "enu_to_geodetic"),
                (coord(0, "x")?, coord(1, "y")?, 0.),
            )?;
            let [lat, lon] = axes(&ll)?;
            let heights = array(&np, &elev.bind(py).call1((&lat, &lon))?)?;
            Ok(frame
                .call_method1(intern!(py, "geodetic_to_enu"), (lat, lon, heights))?
                .get_item(2)?
                .unbind())
        },
    )
}

fn blockers<'p>(
    cx: &Ctx<'p>,
    items: &Obj<'p>,
    bounds: &Obj<'p>,
    paint: bool,
) -> PyResult<List<'p>> {
    let py = cx.py();
    let out = PyList::empty(py);
    if items.is_truthy()? {
        let np = cx.getattr("np")?;
        for item in items.try_iter()? {
            let mut iter = unpack(&item?)?;
            let spec = iter.next().transpose()?.ok_or_else(|| {
                pyo3::exceptions::PyValueError::new_err(
                    "not enough values to unpack (expected at least 1, got 0)",
                )
            })?;
            for rest in iter {
                rest?;
            }
            if paint {
                match spec.getattr("ring") {
                    Ok(r) if r.is_none() => continue,
                    Err(e) if e.is_instance_of::<PyAttributeError>(py) => continue,
                    Err(e) => return Err(e),
                    _ => {}
                }
            }
            out.append(
                spec.getattr("ring")?
                    .add(np.call_method1("array", (bounds.get_item(xy(py)?)?,))?)?,
            )?;
        }
    }
    Ok(out)
}

struct Tile<'a, 'p> {
    cx: &'a Ctx<'p>,
    roads: &'a Ctx<'p>,
    frame: &'a Obj<'p>,
    tx: &'a Obj<'p>,
    ty: &'a Obj<'p>,
    md: &'a Obj<'p>,
    bounds: &'a Obj<'p>,
}
impl<'p> Tile<'_, 'p> {
    fn fetch(&self, paint: bool, bays: &Obj<'p>) -> PyResult<(Obj<'p>, List<'p>)> {
        let py = self.cx.py();
        let layers = if paint {
            ("infrastructure",).into_bound_py_any(py)?
        } else {
            ("infrastructure", "roads").into_bound_py_any(py)?
        };
        let query = PyDict::new(py);
        query.set_item("layers", layers)?;
        query.set_item("kind", "demand")?;
        let kw = PyDict::new(py);
        kw.set_item("margin", 0.)?;
        let keys =
            self.roads
                .call_method("cells_of_tile", (self.frame, self.tx, self.ty), Some(&kw))?;
        let cells = PyList::empty(py);
        let features = PyList::empty(py);
        let infra = |c: &Obj<'p>| {
            c.getattr("layers")?
                .call_method1("get", ("infrastructure",))
        };
        // Map reads for stalls complete before the first layer lookup. Paint
        // reads one cell and its layer together. Keep that ordering on errors.
        for key in keys.try_iter()? {
            let cell = self.md.call_method("cell", (key?,), Some(&query))?;
            if paint {
                features.append(infra(&cell)?)?
            } else {
                cells.append(cell)?
            }
        }
        for cell in cells.iter() {
            features.append(infra(&cell)?)?;
        }
        let opts = PyDict::new(py);
        if paint {
            opts.set_item("paved_only", true)?;
        }
        opts.set_item("bay_rings", bays)?;
        let rings = self
            .cx
            .call_method("lot_rings", (self.frame, features), Some(&opts))?;
        let lines = PyList::empty(py);
        if !paint && rings.is_truthy()? {
            let b = PyModule::import(py, intern!(py, "buildings"))?;
            let layers = PyList::empty(py);
            for cell in cells.iter() {
                layers.append(cell.getattr("layers")?.call_method1("get", ("roads",))?)?;
            }
            let dx = self.bounds.get_item(2)?.sub(self.bounds.get_item(0)?)?;
            let dy = self.bounds.get_item(3)?.sub(self.bounds.get_item(1)?)?;
            let kwargs = PyDict::new(py);
            kwargs.set_item("size", if dy.gt(&dx)? { dy } else { dx })?;
            let rows = b.call_method(
                "road_lines",
                (
                    self.frame,
                    layers,
                    self.bounds.get_item(0)?,
                    self.bounds.get_item(1)?,
                ),
                Some(&kwargs),
            )?;
            let np = self.cx.getattr("np")?;
            for line in rows.try_iter()? {
                lines.append(
                    line?.add(np.call_method1("array", (self.bounds.get_item(xy(py)?)?,))?)?,
                )?;
            }
        }
        Ok((rings, lines))
    }
    fn mapped(
        &self,
        paint: bool,
        separate: &Obj<'p>,
        block: &List<'p>,
    ) -> PyResult<(Obj<'p>, List<'p>)> {
        let py = self.cx.py();
        let bays = if separate.is_truthy()? {
            PyList::empty(py).into_any()
        } else {
            py.None().into_bound(py)
        };
        let result = match self.fetch(paint, &bays) {
            Ok(v) => v,
            Err(e) if e.is_instance_of::<PyException>(py) => {
                (PyList::empty(py).into_any(), PyList::empty(py))
            }
            Err(e) => return Err(e),
        };
        if bays.is_truthy()? {
            block.call_method1("extend", (&bays,))?;
        }
        Ok(result)
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn pk_tile_lot_spots<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    tx: &Obj<'p>,
    ty: &Obj<'p>,
    md: &Obj<'p>,
    elev: &Obj<'p>,
    items: &Obj<'p>,
    existing: &Obj<'p>,
    separate: &Obj<'p>,
) -> PyResult<Obj<'p>> {
    let py = cx.py();
    let roads = PyModule::import(py, intern!(py, "roads"))?;
    let mut keep = if existing.is_truthy()? {
        py.get_type::<PyList>()
            .call1((existing,))?
            .cast_into::<PyList>()?
    } else {
        PyList::empty(py)
    };
    let bounds = roads.call_method1("tile_bbox", (tx, ty))?;
    let block = blockers(cx, items, &bounds, false)?;
    let tile = Tile {
        cx,
        roads: &roads,
        frame,
        tx,
        ty,
        md,
        bounds: &bounds,
    };
    let (rings, lines) = tile.mapped(false, separate, &block)?;
    let np = cx.getattr(intern!(py, "np"))?;
    let mut paths = Vec::new();
    for b in block.as_any().add(&rings)?.try_iter()? {
        let b = b?;
        if b.len()? >= 3 {
            paths.push(cx.call_method1(intern!(py, "Path"), (array(&np, &b)?,))?);
        }
    }
    if !paths.is_empty() && !keep.is_empty() {
        let points = PyList::empty(py);
        let slice = xy(py)?;
        for r in keep.iter() {
            points.append(r.get_item(&slice)?)?;
        }
        let points = np.call_method1("array", (points, np.getattr("float64")?))?;
        let mut remove = np.call_method1("zeros", (keep.len(), py.get_type::<PyBool>()))?;
        for path in paths {
            let hit = path.call_method1("contains_points", (&points,))?;
            remove = remove.call_method1("__ior__", (hit,))?;
        }
        let filtered = PyList::empty(py);
        for (r, d) in keep.iter().zip(remove.try_iter()?) {
            if !(d?.is_truthy()?
                && (separate.is_truthy()? || r.len()? > 4 && r.get_item(4)?.eq(1)?))
            {
                filtered.append(r)?;
            }
        }
        keep = filtered;
    }
    if !rings.is_truthy()? {
        return Ok(keep.into_any());
    }
    let z_at = elevation(cx, frame, elev, false)?;
    keep.as_any().add(cx.call_method1(
        intern!(py, "lot_spots"),
        (rings, bounds, z_at, block, lines),
    )?)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn pk_finish_markings<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    tx: &Obj<'p>,
    ty: &Obj<'p>,
    md: &Obj<'p>,
    elev: &Obj<'p>,
    items: &Obj<'p>,
    marks: &Obj<'p>,
    separate: &Obj<'p>,
) -> PyResult<Obj<'p>> {
    let py = cx.py();
    let roads = PyModule::import(py, intern!(py, "roads"))?;
    let bounds = roads.call_method1("tile_bbox", (tx, ty))?;
    let block = blockers(cx, items, &bounds, true)?;
    let tile = Tile {
        cx,
        roads: &roads,
        frame,
        tx,
        ty,
        md,
        bounds: &bounds,
    };
    let (rings, _) = tile.mapped(true, separate, &block)?;
    let z_at = elevation(cx, frame, elev, true)?;
    let keep = cx.call_method1(
        intern!(py, "drop_covered"),
        (marks, block.as_any().add(&rings)?),
    )?;
    keep.add(cx.call_method1(intern!(py, "lot_markings"), (rings, bounds, z_at, block))?)
}
