//! Parking polygons and road tile assembly.
use pyo3::{
    exceptions::{PyAttributeError, PyException, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyList, PySet, PySlice, PyString, PyTuple},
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

/// A tile's lots from the map cells' layers (parking._tile_layers: read by the caller, a cell can be a download).
struct Tile<'a, 'p> {
    cx: &'a Ctx<'p>,
    frame: &'a Obj<'p>,
    layers: &'a Obj<'p>,
    bounds: &'a Obj<'p>,
}
impl<'p> Tile<'_, 'p> {
    fn column(&self, name: &str) -> PyResult<List<'p>> {
        let out = PyList::empty(self.cx.py());
        for layers in self.layers.try_iter()? {
            out.append(layers?.call_method1("get", (name,))?)?;
        }
        Ok(out)
    }
    fn lots(&self, paint: bool, bays: &Obj<'p>) -> PyResult<(Obj<'p>, List<'p>)> {
        let py = self.cx.py();
        let opts = PyDict::new(py);
        if paint {
            opts.set_item("paved_only", true)?;
        }
        opts.set_item("bay_rings", bays)?;
        let features = self.column("infrastructure")?;
        let rings = self
            .cx
            .call_method("lot_rings", (self.frame, features), Some(&opts))?;
        let lines = PyList::empty(py);
        if !paint && rings.is_truthy()? {
            let b = PyModule::import(py, intern!(py, "buildings"))?;
            let dx = self.bounds.get_item(2)?.sub(self.bounds.get_item(0)?)?;
            let dy = self.bounds.get_item(3)?.sub(self.bounds.get_item(1)?)?;
            let kwargs = PyDict::new(py);
            kwargs.set_item("size", if dy.gt(&dx)? { dy } else { dx })?;
            let rows = b.call_method(
                "road_lines",
                (
                    self.frame,
                    self.column("roads")?,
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
        let none = || (PyList::empty(py).into_any(), PyList::empty(py));
        if self.layers.is_none() {
            return Ok(none());
        }
        let bays = if separate.is_truthy()? {
            PyList::empty(py).into_any()
        } else {
            py.None().into_bound(py)
        };
        let result = match self.lots(paint, &bays) {
            Ok(v) => v,
            Err(e) if e.is_instance_of::<PyException>(py) => none(),
            Err(e) => return Err(e),
        };
        if bays.is_truthy()? {
            block.call_method1("extend", (&bays,))?;
        }
        Ok(result)
    }
}

type Lots<'p> = (List<'p>, Obj<'p>, List<'p>, List<'p>);

/// (the existing spots that stay, the lots' rings, the blockers, the public roads' lines) of parking.tile_lot_spots.
#[pyfunction]
pub(super) fn pk_tile_lots<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    bounds: &Obj<'p>,
    layers: &Obj<'p>,
    items: &Obj<'p>,
    existing: &Obj<'p>,
    separate: &Obj<'p>,
) -> PyResult<Lots<'p>> {
    let py = cx.py();
    let mut keep = if existing.is_truthy()? {
        py.get_type::<PyList>()
            .call1((existing,))?
            .cast_into::<PyList>()?
    } else {
        PyList::empty(py)
    };
    let block = blockers(cx, items, bounds, false)?;
    let tile = Tile {
        cx,
        frame,
        layers,
        bounds,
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
    Ok((keep, rings, block, lines))
}

/// (the paved lots' rings, the blockers) of parking.finish_markings.
#[pyfunction]
pub(super) fn pk_tile_paint<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    bounds: &Obj<'p>,
    layers: &Obj<'p>,
    items: &Obj<'p>,
    separate: &Obj<'p>,
) -> PyResult<(Obj<'p>, List<'p>)> {
    let block = blockers(cx, items, bounds, true)?;
    let tile = Tile {
        cx,
        frame,
        layers,
        bounds,
    };
    let (rings, _) = tile.mapped(true, separate, &block)?;
    Ok((rings, block))
}
