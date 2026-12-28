//! Mapped fixtures. Keep projection, line matching, deterministic trig and height
//! sampling on the same kernels as the other road features.
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PySet, PySlice, PyString},
    IntoPyObjectExt,
};

type Obj<'p> = Bound<'p, PyAny>;
type Ctx<'p> = Bound<'p, PyModule>;

fn tag<'p>(tags: &Obj<'p>, key: &str, default: &str) -> PyResult<Obj<'p>> {
    if let Ok(d) = tags.cast_exact::<PyDict>() {
        return Ok(d
            .get_item(key)?
            .unwrap_or_else(|| PyString::new(tags.py(), default).into_any()));
    }
    tags.call_method1(intern!(tags.py(), "get"), (key, default))
}

fn lower<'p>(tags: &Obj<'p>, key: &str, trim: bool) -> PyResult<Obj<'p>> {
    let py = tags.py();
    let s = tag(tags, key, "")?.str()?.into_any();
    let s = if trim {
        s.call_method0(intern!(py, "strip"))?
    } else {
        s
    };
    s.call_method0(intern!(py, "lower"))
}

// Consume an iterator exactly as a fixed-length unpack would, including
// rejection of excess fields on malformed nodes and model descriptors.
fn fields<'p, const N: usize>(node: &Obj<'p>) -> PyResult<[Obj<'p>; N]> {
    let mut it = node.try_iter().map_err(|e| {
        if e.is_instance_of::<PyTypeError>(node.py()) {
            PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                node.get_type()
                    .name()
                    .map(|s| s.to_string())
                    .unwrap_or_default()
            ))
        } else {
            e
        }
    })?;
    let mut items = Vec::with_capacity(N);
    for _ in 0..N {
        let Some(v) = it.next() else {
            return Err(PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {})",
                items.len()
            )));
        };
        items.push(v?);
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(items.try_into().unwrap())
}

#[pyfunction]
pub(super) fn df_signal_kind(cx: &Ctx<'_>, tags: &Obj<'_>) -> PyResult<Option<&'static str>> {
    let pos = lower(tags, "railway:signal:position", false)?;
    if pos.eq("overhead")? || pos.eq("bridge")? {
        return Ok(None);
    }
    let py = cx.py();
    let mut keys = Vec::new();
    for key in tags.try_iter()? {
        let key = key?;
        if key
            .call_method1(intern!(py, "startswith"), ("railway:signal:",))?
            .is_truthy()?
        {
            keys.push(key);
        }
    }
    let has = |values: &[&str]| -> PyResult<bool> {
        for k in &keys {
            if let Ok(s) = k.cast_exact::<PyString>() {
                if let Ok(s) = s.to_str() {
                    if s.split(':').nth(2).is_some_and(|v| values.contains(&v)) {
                        return Ok(true);
                    }
                    continue;
                }
            }
            if k.call_method1(intern!(py, "count"), (":",))?.ge(2)? {
                let field = k.call_method1(intern!(py, "split"), (":",))?.get_item(2)?;
                for value in values {
                    if field.eq(*value)? {
                        return Ok(true);
                    }
                }
            }
        }
        Ok(false)
    };
    let main = has(&["main", "distant", "combined"])?;
    let minor = has(&["minor", "shunting"])?;
    if pos.eq("ground")? || (minor && !main) {
        return Ok(Some("dwarf"));
    }
    for key in keys {
        if tags
            .call_method1(intern!(py, "get"), (key, ""))?
            .str()?
            .call_method0(intern!(py, "lower"))?
            .eq("dwarf")?
        {
            return Ok(Some("dwarf"));
        }
    }
    Ok(Some("main"))
}

fn model<'py>(pair: &Obj<'py>) -> PyResult<[Obj<'py>; 2]> {
    if let Ok(t) = pair.cast_exact::<pyo3::types::PyTuple>() {
        if t.len() == 2 {
            return Ok([t.get_item(0)?, t.get_item(1)?]);
        }
    }
    fields(pair)
}
fn lamp_value<'py>(
    tags: &Obj<'py>,
    key: &Bound<'py, PyString>,
    default: &Bound<'py, PyString>,
) -> PyResult<Obj<'py>> {
    if let Ok(d) = tags.cast_exact::<PyDict>() {
        return Ok(d
            .get_item(key)?
            .unwrap_or_else(|| default.clone().into_any()));
    }
    tags.call_method1(intern!(tags.py(), "get"), (key, default))
}
#[pyfunction]
pub(super) fn df_lamp_tags<'p>(cx: &Ctx<'p>, tags: &Obj<'p>) -> PyResult<Obj<'p>> {
    use super::surface::{get, normalized};
    let py = cx.py();
    let wp = PyModule::import(py, intern!(py, "worldprops"))?;
    let empty = intern!(py, "");
    let mount = normalized(lamp_value(tags, intern!(py, "lamp_mount"), empty)?, false)?;
    if cx
        .getattr(intern!(py, "NO_POST_MOUNTS"))?
        .contains(&mount)?
    {
        return Ok(py.None().into_bound(py));
    }
    let models = wp.getattr(intern!(py, "MAPPED_LAMP_MODELS"))?;
    let fallback = [
        intern!(py, "streetlight").clone().into_any(),
        wp.getattr(intern!(py, "STREET_LAMP_H"))?,
    ];
    let [mut group, mut height] = if let Ok(d) = models.cast_exact::<PyDict>() {
        match d.get_item(mount)? {
            Some(pair) => model(&pair)?,
            None => fallback,
        }
    } else {
        model(&models.call_method1(intern!(py, "get"), (mount, (&fallback[0], &fallback[1])))?)?
    };
    let multiple = || -> PyResult<bool> {
        let s = lamp_value(tags, intern!(py, "light:count"), intern!(py, "1"))?.str()?;
        if let Ok(raw) = s.to_str() {
            let first = raw.split(';').next().unwrap_or("");
            if first.len() == 1 && first.as_bytes()[0].is_ascii_digit() {
                return Ok(first.as_bytes()[0] >= b'2');
            }
        }
        let value = s.call_method1(intern!(py, "split"), (";",))?.get_item(0)?;
        py.get_type::<PyInt>().call1((value,))?.ge(2)
    };
    let double = match multiple() {
        Err(e) if e.is_instance_of::<PyValueError>(py) => false,
        r => r?,
    };
    if double
        && (group.eq(intern!(py, "streetlight"))?
            || group.eq(intern!(py, "streetlight_straight_mast"))?)
    {
        [group, height] = model(
            &wp.getattr(intern!(py, "MAPPED_LAMP_MODELS"))?
                .get_item(intern!(py, "double_arm"))?,
        )?;
    }
    let mut colour = get(
        &cx.getattr(intern!(py, "LAMP_COLOURS"))?,
        normalized(lamp_value(tags, intern!(py, "light:colour"), empty)?, false)?,
    )?;
    if colour.is_none() {
        for key in [intern!(py, "lamp_type"), intern!(py, "light:method")] {
            colour = get(
                &cx.getattr(intern!(py, "LAMP_TYPE_COLOURS"))?,
                normalized(lamp_value(tags, key, empty)?, true)?,
            )?;
            if colour.is_truthy()? {
                break;
            }
        }
    }
    if !colour.ne(intern!(py, "orange"))? {
        colour = py.None().into_bound(py)
    }
    (group, height, colour).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn df_rail_lines_of<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    cells: &Obj<'p>,
) -> PyResult<Bound<'p, PyList>> {
    let py = cx.py();
    let np = PyModule::import(py, "numpy")?;
    let geom = PyModule::import(py, "mapgeom")?;
    let roads = PyModule::import(py, "roads")?;
    let out = PyList::empty(py);
    let seen = PySet::empty(py)?;
    let array = np.getattr(intern!(py, "asarray"))?;
    for cell in cells.try_iter()? {
        let cell = cell?;
        if cell.is_none() || cell.len()? == 0 {
            continue;
        }
        let sub = cell
            .getattr(intern!(py, "attrs"))?
            .call_method1(intern!(py, "get"), ("subtype",))?;
        if sub.is_none() {
            continue;
        }
        let strings = array
            .call1((sub,))?
            .call_method1(intern!(py, "astype"), (py.get_type::<PyString>(),))?;
        let mask = strings.rich_compare("rail", pyo3::basic::CompareOp::Eq)?;
        let indices = np
            .call_method1(intern!(py, "flatnonzero"), (mask,))?
            .call_method0(intern!(py, "tolist"))?;
        for i in indices.try_iter()? {
            let i = i?;
            let id = cell.getattr(intern!(py, "ids"))?.get_item(&i)?.str()?;
            if seen.contains(&id)? {
                continue;
            }
            seen.add(id)?;
            for part in roads
                .call_method1(intern!(py, "ground_parts"), (&cell, i))?
                .try_iter()?
            {
                let [e, n] =
                    fields(&geom.call_method1(intern!(py, "enu_xy"), (&cell, frame, part?))?)?;
                out.append(
                    np.getattr(intern!(py, "c_"))?
                        .get_item((array.call1((e,))?, array.call1((n,))?))?,
                )?;
            }
        }
    }
    Ok(out)
}

fn line<'p>(np: &Ctx<'p>, points: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = np.py();
    let array = np.call_method1(
        intern!(py, "asarray"),
        (points, np.getattr(intern!(py, "float64"))?),
    )?;
    let slice = py.get_type::<PySlice>();
    let xy = array.get_item((slice.call1((py.None(),))?, slice.call1((2,))?))?;
    np.call_method1(intern!(py, "ascontiguousarray"), (xy,))
}

fn kernel<'p>(py: Python<'p>, name: &str) -> PyResult<Obj<'p>> {
    let fast = PyModule::import(py, "fast")?;
    fast.call_method1(intern!(py, "require"), (612, name))?;
    fast.getattr(intern!(py, "_ef"))
}

#[pyfunction]
pub(super) fn df_tile_kerbs<'p>(
    cx: &Ctx<'p>,
    roads: &Obj<'p>,
    nodes: &Obj<'p>,
) -> PyResult<Bound<'p, PyList>> {
    let py = cx.py();
    let np = PyModule::import(py, "numpy")?;
    let out = PyList::empty(py);
    if !cx.getattr(intern!(py, "CALMING"))?.is_truthy()?
        || !nodes.is_truthy()?
        || !roads.is_truthy()?
    {
        return Ok(out);
    }
    let mut paved = Vec::new();
    for r in roads.try_iter()? {
        let r = r?;
        let kind = r.get_item(1)?.getattr(intern!(py, "kind"))?;
        if (kind.eq("paved")? || kind.eq("cobble")?) && r.get_item(2)?.len()? >= 2 {
            paved.push(r)
        }
    }
    let rows = PyList::empty(py);
    for n in nodes.try_iter()? {
        let [x, y, tags, _] = fields(&n?)?;
        let v = tags.call_method1(intern!(py, "get"), ("traffic_calming",))?;
        if !v.is_truthy()? {
            continue;
        }
        let kinds = v
            .str()?
            .call_method0(intern!(py, "lower"))?
            .call_method1(intern!(py, "split"), (";",))?;
        for word in kinds.try_iter()? {
            let k = cx.getattr(intern!(py, "KERB_KINDS"))?.call_method1(
                intern!(py, "get"),
                (word?.call_method0(intern!(py, "strip"))?,),
            )?;
            if !k.is_none() {
                rows.append(PyList::new(
                    py,
                    [
                        x,
                        y,
                        k,
                        0.0.into_bound_py_any(py)?,
                        0.0.into_bound_py_any(py)?,
                        0.0.into_bound_py_any(py)?,
                    ],
                )?)?;
                break;
            }
        }
    }
    if rows.len() == 0 || paved.is_empty() {
        return Ok(out);
    }
    let api = kernel(py, "drive_marks")?;
    let lines = PyList::empty(py);
    for r in &paved {
        lines.append(line(&np, &r.get_item(2)?)?)?;
    }
    let mut half = Vec::with_capacity(paved.len());
    for r in &paved {
        let width = r.get_item(1)?.getattr(intern!(py, "width"))?;
        half.push(py.get_type::<PyFloat>().call1((width,))?.extract::<f64>()? / 2.0);
    }
    let pts = np.call_method1(
        intern!(py, "array"),
        (rows, np.getattr(intern!(py, "float64"))?),
    )?;
    let paths = api.call_method1(
        intern!(py, "drive_marks"),
        (
            lines,
            half,
            vec![0; paved.len()],
            vec![1; paved.len()],
            pts,
            cx.getattr(intern!(py, "MARK_REACH_M"))?,
            false,
            8,
        ),
    )?;
    for p in paths.try_iter()? {
        let p = np.call_method1(
            intern!(py, "asarray"),
            (p?, np.getattr(intern!(py, "float64"))?),
        )?;
        let zeros = np.call_method1(intern!(py, "zeros"), (p.len()?,))?;
        out.append(np.getattr(intern!(py, "c_"))?.get_item((p, zeros))?)?;
    }
    Ok(out)
}

struct Placement<'p> {
    group: &'static str,
    xy: [f64; 2],
    yaw: f64,
    height: f64,
    tint: Obj<'p>,
}

#[pyfunction]
pub(super) fn df_rail_rows<'p>(
    cx: &Ctx<'p>,
    frame: &Obj<'p>,
    bounds: &Obj<'p>,
    nodes: &Obj<'p>,
    rail_lines: &Obj<'p>,
    elev: &Obj<'p>,
    left_running: &Obj<'p>,
) -> PyResult<Bound<'p, PyList>> {
    let py = cx.py();
    let np = PyModule::import(py, "numpy")?;
    let dnp = PyModule::import(py, "dnp")?;
    let area = PyModule::import(py, "areaprops")?;
    let out = PyList::empty(py);
    if !cx.getattr(intern!(py, "RAIL_PROPS"))?.is_truthy()?
        || !nodes.is_truthy()?
        || !rail_lines.is_truthy()?
    {
        return Ok(out);
    }
    let mut points = Vec::new();
    for node in nodes.try_iter()? {
        let node = node?;
        let kind = node
            .get_item(2)?
            .call_method1(intern!(py, "get"), ("railway",))?;
        if !(kind.eq("signal")? || kind.eq("switch")?) {
            continue;
        }
        let x = node.get_item(0)?;
        if !bounds.get_item(0)?.le(&x)? || !x.lt(bounds.get_item(2)?)? {
            continue;
        }
        let y = node.get_item(1)?;
        if bounds.get_item(1)?.le(&y)? && y.lt(bounds.get_item(3)?)? {
            points.push(node)
        }
    }
    if points.is_empty() {
        return Ok(out);
    }
    let api = kernel(py, "line_feet")?;
    let lines = PyList::empty(py);
    for track in rail_lines.try_iter()? {
        let track = track?;
        if track.len()? >= 2 {
            lines.append(line(&np, &track)?)?
        }
    }
    if lines.len() == 0 {
        return Ok(out);
    }
    let coords = PyList::empty(py);
    for pt in &points {
        coords.append(PyList::new(py, [pt.get_item(0)?, pt.get_item(1)?])?)?
    }
    let float64 = np.getattr(intern!(py, "float64"))?;
    let arr = np.call_method1(intern!(py, "array"), (coords, &float64))?;
    let pts = np.call_method1(intern!(py, "ascontiguousarray"), (arr,))?;
    let feet = api
        .call_method1(intern!(py, "line_feet"), (lines, pts))?
        .call_method0(intern!(py, "tolist"))?;
    let round = PyModule::import(py, "builtins")?.getattr(intern!(py, "round"))?;
    let mut rows = Vec::new();
    for (node, ft) in points.iter().zip(feet.try_iter()?) {
        let [_, _, tags, nid] = fields(node)?;
        let ft = ft?;
        if py.get_type::<PyInt>().call1((ft.get_item(0)?,))?.lt(0)?
            || ft.get_item(5)?.gt(cx.getattr(intern!(py, "RAIL_ON_M"))?)?
        {
            continue;
        }
        let mut ux = ft.get_item(3)?.extract::<f64>()?;
        let mut uy = ft.get_item(4)?.extract::<f64>()?;
        if lower(&tags, "railway:signal:direction", false)?.eq("backward")? {
            ux = -ux;
            uy = -uy;
        }
        let cx0 = ft.get_item(1)?.extract::<f64>()?;
        let cy0 = ft.get_item(2)?.extract::<f64>()?;
        let hash = area.call_method1(intern!(py, "_h01"), (nid, "r"))?;
        let tint = round.call1((0.3.into_bound_py_any(py)?.mul(hash)?, 4))?;
        let signal = tags
            .call_method1(intern!(py, "get"), ("railway",))?
            .eq("signal")?;
        let (group, height, side, off) = if signal {
            let kind = cx.call_method1(intern!(py, "_signal_kind"), (&tags,))?;
            if kind.is_none() {
                continue;
            }
            let pos = lower(&tags, "railway:signal:position", false)?;
            let side = if pos.eq("left")? || (pos.ne("right")? && left_running.is_truthy()?) {
                -1.0
            } else {
                1.0
            };
            if kind.eq("main")? {
                (
                    "dp_rsignal",
                    4.75,
                    side,
                    cx.getattr(intern!(py, "SIGNAL_OFF_M"))?,
                )
            } else {
                (
                    "dp_rsignal_dwarf",
                    0.8,
                    side,
                    cx.getattr(intern!(py, "DWARF_OFF_M"))?,
                )
            }
        } else {
            let side = if lower(&tags, "railway:turnout_side", false)?.eq("right")? {
                -1.0
            } else {
                1.0
            };
            (
                "dp_point",
                0.37,
                side,
                cx.getattr(intern!(py, "POINT_OFF_M"))?,
            )
        };
        let off = off.extract::<f64>()?;
        let xy = [cx0 + uy * side * off, cy0 + (-ux) * side * off];
        // Keep NumPy scalar operands, the deterministic atan2 kernel, degrees
        // conversion and Python modulo. Rust rem_euclid differs at signed zero.
        let ux = float64.call1((ux,))?;
        let uy = float64.call1((uy,))?;
        let theta = dnp.call_method1(intern!(py, "arctan2"), (uy, ux))?;
        let deg = np
            .call_method1(intern!(py, "degrees"), (theta,))?
            .extract::<f64>()?;
        let yaw = if signal { deg - 90.0 } else { deg };
        rows.push(Placement {
            group,
            height,
            xy,
            yaw,
            tint,
        });
    }
    if rows.is_empty() {
        return Ok(out);
    }
    let xy: Vec<_> = rows.iter().map(|p| (p.xy[0], p.xy[1])).collect();
    let arr = np.call_method1(intern!(py, "array"), (xy, &float64))?;
    let all = py.get_type::<PySlice>().call1((py.None(),))?;
    let z = area.call_method1(
        intern!(py, "_z"),
        (
            frame,
            elev,
            arr.get_item((&all, 0))?,
            arr.get_item((&all, 1))?,
        ),
    )?;
    let heights = z.call_method0(intern!(py, "tolist"))?;
    for (p, zz) in rows.into_iter().zip(heights.try_iter()?) {
        let zz = py.get_type::<PyFloat>().call1((zz?,))?;
        let turn = p.yaw.into_bound_py_any(py)?.rem(360.0)?;
        out.append(PyList::new(
            py,
            [
                p.group.into_bound_py_any(py)?,
                round.call1((p.xy[0], 2))?,
                round.call1((p.xy[1], 2))?,
                round.call1((zz, 2))?,
                round.call1((turn, 1))?,
                1.0.into_bound_py_any(py)?,
                p.height.into_bound_py_any(py)?,
                p.tint,
            ],
        )?)?;
    }
    Ok(out)
}
