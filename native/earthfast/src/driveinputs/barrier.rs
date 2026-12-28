//! Mapped barriers. Preserve first-seen point IDs and the road worker's line order.
//! The line_feet kernel uses indices into the filtered road list.
use pyo3::{
    exceptions::{PyException, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyList, PySlice, PyString},
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn get<'py>(o: &Obj<'py>, k: &str) -> PyResult<Obj<'py>> {
    o.call_method1(intern!(o.py(), "get"), (k,))
}

fn offset<'py>(f: &Obj<'py>, i: usize) -> PyResult<Obj<'py>> {
    let py = f.py();
    f.getattr(intern!(py, "coord_off"))?.get_item(
        f.getattr(intern!(py, "ring_off"))?
            .get_item(f.getattr(intern!(py, "part_off"))?.get_item(i)?)?,
    )
}

fn col<'py>(a: &Obj<'py>, i: usize) -> PyResult<Obj<'py>> {
    let py = a.py();
    a.get_item((py.get_type::<PySlice>().call1((py.None(),))?, i))
}

fn unpack<'py>(v: &Obj<'py>, n: usize) -> PyResult<Vec<Obj<'py>>> {
    let mut it = match v.try_iter() {
        Err(e)
            if e.is_instance_of::<PyTypeError>(v.py())
                && !v.get_type().hasattr("__iter__")?
                && !v.get_type().hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                v.get_type().name()?
            )))
        }
        r => r?,
    };
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {n}, got {i})"
            ))
        })?);
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {n})"
        )));
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn df_infra_points<'py>(
    cx: &Ctx<'py>,
    md: &Obj<'py>,
    keys: &Obj<'py>,
    frame: &Obj<'py>,
    classes: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let json = PyModule::import(py, "json")?;
    let np = PyModule::import(py, "numpy")?;
    let geom = PyModule::import(py, "mapgeom")?;
    let builtins = PyModule::import(py, "builtins")?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("layers", ("infrastructure",))?;
    kwargs.set_item("kind", "demand")?;
    let got = PyDict::new(py);
    for key in keys.try_iter()? {
        let key = key?;
        let cell = md
            .call_method(intern!(py, "cell"), (key,), Some(&kwargs))
            .and_then(|c| c.getattr(intern!(py, "layers")))
            .and_then(|l| get(&l, "infrastructure"));
        let f = match cell {
            Err(e) if e.is_instance_of::<PyException>(py) => continue,
            other => other?,
        };
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        let cls = get(&f.getattr(intern!(py, "attrs"))?, "class")?;
        if cls.is_none() {
            continue;
        }
        let tags = get(&f.getattr(intern!(py, "attrs"))?, "tags")?;
        let names = np
            .call_method1("asarray", (&cls,))?
            .call_method1("astype", (py.get_type::<PyString>(),))?;
        let matches =
            np.call_method1("isin", (names, builtins.call_method1("list", (classes,))?))?;
        let indices = np
            .call_method1("flatnonzero", (matches,))?
            .call_method0("tolist")?;
        for i in indices.try_iter()? {
            let i = i?.extract::<usize>()?;
            if !builtins
                .call_method1("int", (f.getattr(intern!(py, "kind"))?.get_item(i)?,))?
                .eq(geom.getattr(intern!(py, "POINT"))?)?
            {
                continue;
            }
            let id = f.getattr(intern!(py, "ids"))?.get_item(i)?.str()?;
            if got.contains(&id)? {
                continue;
            }
            let slice = py
                .get_type::<PySlice>()
                .call1((offset(&f, i)?, offset(&f, i + 1)?))?;
            let kw = PyDict::new(py);
            kw.set_item("axis", 0)?;
            let coords = f
                .getattr(intern!(py, "lonlat"))?
                .get_item(slice)?
                .call_method(intern!(py, "mean"), (), Some(&kw))?;
            let coords = unpack(&coords, 2)?;
            let lo = builtins.call_method1("float", (&coords[0],))?;
            let la = builtins.call_method1("float", (&coords[1],))?;
            let raw = if tags.is_none() {
                Ok(PyDict::new(py).into_any())
            } else {
                tags.get_item(i)
                    .and_then(|v| v.str())
                    .and_then(|s| json.call_method1(intern!(py, "loads"), (s,)))
            };
            let t = match raw {
                Ok(t) if t.is_instance_of::<PyDict>() => t,
                Err(e) if !e.is_instance_of::<PyValueError>(py) => return Err(e),
                _ => PyDict::new(py).into_any(),
            };
            got.set_item(id, (lo, la, cls.get_item(i)?.str()?, t))?;
        }
    }
    let out = PyList::empty(py);
    if got.is_empty() {
        return Ok(out);
    }
    let ids = builtins.call_method1("sorted", (&got,))?;
    let mut rows = Vec::with_capacity(got.len());
    let coords = PyList::empty(py);
    for id in ids.try_iter()? {
        let id = id?;
        let record = got.as_any().get_item(&id)?;
        coords.append(PyList::new(py, [record.get_item(0)?, record.get_item(1)?])?)?;
        rows.push((id, record));
    }
    let ll = np.call_method1("array", (coords, np.getattr("float64")?))?;
    let projected = frame.call_method1("geodetic_to_enu", (col(&ll, 1)?, col(&ll, 0)?, 0.0))?;
    let projected = unpack(&projected, 3)?;
    let e = np.call_method1("asarray", (&projected[0],))?;
    let n = np.call_method1("asarray", (&projected[1],))?;
    let mut east = e.try_iter()?;
    let mut north = n.try_iter()?;
    for (id, record) in rows {
        let Some(x) = east.next().transpose()? else {
            break;
        };
        let Some(y) = north.next().transpose()? else {
            break;
        };
        out.append((
            builtins.call_method1("float", (x,))?,
            builtins.call_method1("float", (y,))?,
            record.get_item(2)?,
            record.get_item(3)?,
            id,
        ))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn df_routed_of<'py>(cx: &Ctx<'py>, cells: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = cx.py();
    let nav = PyModule::import(py, "navgraph")?;
    let roads = PyModule::import(py, "roads")?;
    let out = PyDict::new(py);
    for f in cells.try_iter()? {
        let f = f?;
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        let cls = get(&f.getattr(intern!(py, "attrs"))?, "class")?;
        let sub = get(&f.getattr(intern!(py, "rules"))?, "subclass")?;
        for i in 0..f.len()? {
            let c = if cls.is_none() {
                intern!(py, "unknown").clone()
            } else {
                cls.get_item(i)?.str()?
            };
            let routed = nav.getattr(intern!(py, "DRIVE"))?.contains(c)? && {
                let rule = roads.call_method1(intern!(py, "_rule_value"), (&sub, i))?;
                !nav.getattr(intern!(py, "SKIP_SUBCLASSES"))?
                    .contains(rule)?
            };
            out.set_item(f.getattr(intern!(py, "ids"))?.get_item(i)?.str()?, routed)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn df_on_roads<'py>(
    cx: &Ctx<'py>,
    roads: &Obj<'py>,
    pts: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let np = PyModule::import(py, "numpy")?;
    let fast = PyModule::import(py, "fast")?;
    fast.call_method1("require", (612, "line_feet"))?;
    let lines = PyList::empty(py);
    let all = py.get_type::<PySlice>().call1((py.None(),))?;
    let xy = py.get_type::<PySlice>().call1((2,))?;
    let f64 = np.getattr("float64")?;
    for r in roads.try_iter()? {
        let a = np.call_method1(intern!(py, "asarray"), (r?.get_item(2)?, &f64))?;
        lines.append(np.call_method1(
            intern!(py, "ascontiguousarray"),
            (a.get_item((&all, &xy))?,),
        )?)?;
    }
    let kernel = fast.getattr("_ef")?.getattr("line_feet")?;
    let points = np
        .call_method1("asarray", (pts, f64))?
        .call_method1("reshape", (-1, 2))?;
    kernel.call1((lines, np.call_method1("ascontiguousarray", (points,))?))
}

struct Selected<'py> {
    points: Vec<Obj<'py>>,
    roads: Vec<Obj<'py>>,
    feet: Vec<Obj<'py>>,
}
fn selected<'py>(
    cx: &Ctx<'py>,
    points: &Obj<'py>,
    roads: &Obj<'py>,
    bbox: &Obj<'py>,
    grid: bool,
) -> PyResult<Selected<'py>> {
    let py = cx.py();
    let mut pts = Vec::new();
    for p in points.try_iter()? {
        let p = p?;
        let class = p.get_item(2)?;
        if if grid {
            !class.eq(intern!(py, "cattle_grid"))?
        } else {
            !class.ne(intern!(py, "cattle_grid"))?
        } {
            continue;
        }
        let x0 = bbox.get_item(0)?;
        let x = p.get_item(0)?;
        if !x0.le(&x)? || !x.lt(bbox.get_item(2)?)? {
            continue;
        }
        let y0 = bbox.get_item(1)?;
        let y = p.get_item(1)?;
        if y0.le(&y)? && y.lt(bbox.get_item(3)?)? {
            pts.push(p)
        }
    }
    let mut valid = Vec::new();
    for r in roads.try_iter()? {
        let r = r?;
        if r.get_item(2)?.len()? >= 2 {
            valid.push(r)
        }
    }
    let mut feet = Vec::new();
    if !pts.is_empty() && !valid.is_empty() {
        let xy = PyList::empty(py);
        for p in &pts {
            xy.append((p.get_item(0)?, p.get_item(1)?))?;
        }
        let mapped = cx.call_method1("_on_roads", (PyList::new(py, &valid)?, xy))?;
        feet = mapped.call_method0("tolist")?.extract()?;
    }
    Ok(Selected {
        points: pts,
        roads: valid,
        feet,
    })
}

type XY = [f64; 2];
#[derive(Clone, Copy)]
struct Foot {
    c: XY,
    u: XY,
    half: f64,
}
impl Foot {
    fn left(self) -> XY {
        [-self.u[1], self.u[0]]
    }
    fn edge(self, side: f64, pad: f64) -> XY {
        let left = self.left();
        [
            self.c[0] + left[0] * side * (self.half + pad),
            self.c[1] + left[1] * side * (self.half + pad),
        ]
    }
    fn grid(self, h: f64) -> [XY; 4] {
        let left = self.left();
        let [dx, dy] = [self.u[0] * h, self.u[1] * h];
        let [lx, ly] = [left[0] * self.half, left[1] * self.half];
        let [x, y] = self.c;
        [
            [x - dx - lx, y - dy - ly],
            [x + dx - lx, y + dy - ly],
            [x + dx + lx, y + dy + ly],
            [x - dx + lx, y - dy + ly],
        ]
    }
}

fn mapped<'py>(
    cx: &Ctx<'py>,
    builtins: &Ctx<'py>,
    roads: &[Obj<'py>],
    ft: &Obj<'py>,
    grid: bool,
) -> PyResult<Option<(Obj<'py>, Foot)>> {
    let py = cx.py();
    let li = builtins
        .call_method1(intern!(py, "int"), (ft.get_item(0)?,))?
        .extract::<isize>()?;
    if li < 0 {
        return Ok(None);
    }
    let row = roads
        .get(li as usize)
        .ok_or_else(|| pyo3::exceptions::PyIndexError::new_err("list index out of range"))?;
    let id = if grid {
        py.None().into_bound(py)
    } else {
        row.get_item(0)?
    };
    let width = row.get_item(1)?.getattr(intern!(py, "width"))?;
    let half = builtins
        .call_method1(intern!(py, "float"), (width,))?
        .extract::<f64>()?
        / 2.0;
    if ft
        .get_item(5)?
        .gt(half + cx.getattr(intern!(py, "BARRIER_ON_M"))?.extract::<f64>()?)?
    {
        return Ok(None);
    }
    let u = [ft.get_item(3)?.extract()?, ft.get_item(4)?.extract()?];
    let c = [ft.get_item(1)?.extract()?, ft.get_item(2)?.extract()?];
    Ok(Some((id, Foot { c, u, half })))
}

struct Prop<'py> {
    group: String,
    position: XY,
    yaw: f64,
    height: f64,
    tint: Obj<'py>,
}

#[pyfunction]
pub(super) fn df_barrier_rows<'py>(
    cx: &Ctx<'py>,
    frame: &Obj<'py>,
    box_: &Obj<'py>,
    points: &Obj<'py>,
    roads: &Obj<'py>,
    elev: &Obj<'py>,
    routed: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let np = PyModule::import(py, "numpy")?;
    let dnp = PyModule::import(py, "dnp")?;
    let area = PyModule::import(py, "areaprops")?;
    let selected = selected(cx, points, roads, box_, false)?;
    let builtins = PyModule::import(py, "builtins")?;
    let out = PyList::empty(py);
    let mut rows = Vec::new();
    for (p, ft) in selected.points.iter().zip(&selected.feet) {
        let args = unpack(p, 5)?;
        let cls = &args[2];
        let Some((rf, foot)) = mapped(cx, &builtins, &selected.roads, ft, false)? else {
            continue;
        };
        let on_ai = routed.call_method1(intern!(py, "get"), (rf, true))?;
        let closed = !on_ai.is_truthy()? && {
            let access = args[3]
                .call_method1(intern!(py, "get"), ("access", ""))?
                .str()?
                .call_method0(intern!(py, "lower"))?;
            cx.getattr(intern!(py, "CLOSED_ACCESS"))?.contains(access)?
        };
        // Retain numpy scalar arguments for dnp's deterministic binary operation.
        let u = np.call_method1(intern!(py, "array"), (foot.u,))?;
        let theta = dnp.call_method1(intern!(py, "arctan2"), (u.get_item(1)?, u.get_item(0)?))?;
        let yaw = np
            .call_method1(intern!(py, "degrees"), (theta,))?
            .extract::<f64>()?;
        let left = yaw + 90.0;
        let hash = area.call_method1(intern!(py, "_h01"), (&args[4], "r"))?;
        let tint = builtins.call_method1(
            intern!(py, "round"),
            (0.3.into_bound_py_any(py)?.mul(hash)?, 4),
        )?;
        let mut emit = |name: &str, position: XY, yaw: f64, height: f64| {
            let mut angle = yaw % 360.0;
            if angle < 0.0 {
                angle += 360.0
            }
            if angle == 0.0 {
                angle = 0.0
            }
            rows.push(Prop {
                group: name.to_owned(),
                position,
                yaw: angle,
                height,
                tint: tint.clone(),
            });
        };
        let pad = || cx.getattr(intern!(py, "EDGE_PAD_M"))?.extract::<f64>();
        let width = 2.0 * foot.half;
        if cls.eq("gate")? || cls.eq("swing_gate")? {
            let length = cx.getattr(intern!(py, "GATE_LEAF_M"))?.extract::<f64>()?;
            let n = if width <= length + 0.4 { 1 } else { 2 };
            let leaf = ((width / f64::from(n)) / length).max(0.8).min(1.25);
            for k in 0..n {
                let side = if k == 0 { -1.0 } else { 1.0 };
                let angle = if closed {
                    left + if k == 0 { 0.0 } else { 180.0 }
                } else {
                    yaw + 180.0
                };
                emit("dp_gate", foot.edge(side, pad()?), angle, 1.35 * leaf);
            }
        } else if cls.eq("lift_gate")? {
            let cabinet = foot.edge(-1.0, pad()?);
            if closed {
                emit("dp_liftgate", cabinet, left, 1.04)
            } else {
                emit("dp_liftgate_up", cabinet, left, 5.55)
            }
        } else if cls.eq("height_restrictor")? {
            let widths = cx.getattr(intern!(py, "HR_WIDTHS"))?;
            let mut chosen = widths.get_item(-1)?;
            for item in widths.try_iter()? {
                let item = item?;
                if item.ge(width + 0.2)? {
                    chosen = item;
                    break;
                }
            }
            emit(&format!("dp_hr{}", chosen.str()?), foot.c, left, 2.5);
        } else if cls.eq("bollard")? {
            if closed || !on_ai.is_truthy()? {
                emit(
                    "dp_bollard",
                    [
                        builtins.call_method1("float", (&args[0],))?.extract()?,
                        builtins.call_method1("float", (&args[1],))?.extract()?,
                    ],
                    0.0,
                    0.95,
                );
            } else {
                for side in [-1.0, 1.0] {
                    emit("dp_bollard", foot.edge(side, pad()?), 0.0, 0.95)
                }
            }
        }
    }
    if rows.is_empty() {
        return Ok(out);
    }
    let xy = np.call_method1(
        "array",
        (
            PyList::new(py, rows.iter().map(|r| r.position))?,
            np.getattr("float64")?,
        ),
    )?;
    let heights = area
        .call_method1("_z", (frame, elev, col(&xy, 0)?, col(&xy, 1)?))?
        .call_method0("tolist")?;
    let round = builtins.getattr("round")?;
    for (row, z) in rows.into_iter().zip(heights.try_iter()?) {
        let values = PyList::empty(py);
        values.append(row.group)?;
        for v in row.position {
            values.append(round.call1((v, 2))?)?;
        }
        values.append(round.call1((builtins.call_method1("float", (z?,))?, 2))?)?;
        values.append(round.call1((row.yaw, 1))?)?;
        values.append(1.0)?;
        values.append(row.height)?;
        values.append(row.tint)?;
        out.append(values)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn df_cattle_grid_chunks<'py>(
    cx: &Ctx<'py>,
    points: &Obj<'py>,
    roads: &Obj<'py>,
    box_: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let _np = PyModule::import(py, "numpy")?;
    let selected = selected(cx, points, roads, box_, true)?;
    let out = PyList::empty(py);
    let builtins = PyModule::import(py, "builtins")?;
    let round = builtins.getattr("round")?;
    for ft in &selected.feet {
        let Some((_, foot)) = mapped(cx, &builtins, &selected.roads, ft, true)? else {
            continue;
        };
        let len = cx
            .getattr(intern!(py, "CATTLE_GRID_LEN_M"))?
            .extract::<f64>()?;
        let width = 2.0 * foot.half;
        let chunk = PyDict::new(py);
        chunk.set_item("m", cx.getattr("CATTLE_GRID_MAT")?)?;
        chunk.set_item("w", 0.0)?;
        chunk.set_item("tl", 1.0)?;
        chunk.set_item("p", 30)?;
        chunk.set_item("layer", "mark")?;
        let poly = PyList::empty(py);
        for [x, y] in foot.grid(len / 2.0) {
            poly.append(PyList::new(
                py,
                [
                    round.call1((x, 3))?,
                    round.call1((y, 3))?,
                    0.0.into_bound_py_any(py)?,
                ],
            )?)?;
        }
        chunk.set_item("poly", poly)?;
        chunk.set_item("uvq", [[0.0, 0.0], [len, 0.0], [len, width], [0.0, width]])?;
        chunk.set_item("n", PyList::empty(py))?;
        out.append(chunk)?;
    }
    Ok(out)
}
