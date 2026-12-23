//! Country styles and OSM lane boundary choices. Keep numeric operations on
//! the original scalars: widths and counts can come from NumPy columns.
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyList, PyString, PyTuple},
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn mk_style<'py>(
    cx: &Ctx<'py>,
    country: &Obj<'py>,
    lon: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let code = match country.cast_exact::<PyString>() {
        Ok(s)
            if s.to_str()
                .is_ok_and(|t| t.is_ascii() && !t.bytes().any(|b| b.is_ascii_lowercase())) =>
        {
            country.clone()
        }
        _ if country.is_truthy()? => country.str()?.call_method0(intern!(py, "upper"))?,
        _ => intern!(py, "").clone().into_any(),
    };
    let styles = cx.getattr(intern!(py, "STYLES"))?;
    if let Ok(d) = styles.cast_exact::<PyDict>() {
        if let Some(style) = d.get_item(&code)? {
            return Ok(style);
        }
    } else if styles.contains(&code)? {
        return styles.get_item(code);
    }
    if cx.getattr(intern!(py, "YELLOW_CENTRE"))?.contains(&code)? {
        return cx.getattr(intern!(py, "_YELLOW"));
    }
    if !code.is_truthy()? && !lon.is_none() {
        let longitude = py.get_type::<PyFloat>().call1((lon,))?.extract::<f64>()?;
        if (-170.0..=-30.0).contains(&longitude) {
            return cx.getattr(intern!(py, "_US"));
        }
    }
    cx.getattr(intern!(py, "_WHITE"))
}

#[pyfunction]
pub(super) fn mk_count<'py>(cx: &Ctx<'py>, value: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    PyModule::import(py, intern!(py, "roadlanes"))?.call_method1(intern!(py, "count"), (value, 0))
}

fn missing(v: &Obj<'_>) -> PyResult<bool> {
    let py = v.py();
    if v.is_exact_instance_of::<PyString>() {
        return v.is_empty();
    }
    Ok(v.is_none() || py.None().bind(py).eq(v)? || intern!(py, "").as_any().eq(v)?)
}

#[pyfunction]
pub(super) fn mk_vals<'py>(cx: &Ctx<'py>, v: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if missing(v)? {
        return Ok(py.None().into_bound(py));
    }
    let value = v.str()?;
    // Only skip Python's whitespace rules for ordinary printable ASCII.
    if let Ok(s) = value.to_str() {
        if s.bytes().all(|c| c.is_ascii_graphic() || c == b' ') {
            let parts = PyList::empty(py);
            for part in s.split('|') {
                parts.append(part.trim_matches(' '))?;
            }
            return Ok(parts.into_any());
        }
    }
    let parts = value.call_method1(intern!(py, "split"), (intern!(py, "|"),))?;
    let clean = PyList::empty(py);
    for item in parts.try_iter()? {
        clean.append(item?.call_method0(intern!(py, "strip"))?)?;
    }
    Ok(clean.into_any())
}

#[pyfunction]
pub(super) fn mk_no_change<'py>(cx: &Ctx<'py>, a: &Obj<'py>, b: &Obj<'py>) -> PyResult<bool> {
    if let (Ok(a), Ok(b)) = (a.cast_exact::<PyString>(), b.cast_exact::<PyString>()) {
        return Ok(matches!(a.to_str(), Ok("no" | "not_right" | "only_left"))
            || matches!(b.to_str(), Ok("no" | "not_left" | "only_right")));
    }
    let py = cx.py();
    let yes = intern!(py, "yes").as_any();
    let a = if a.is_truthy()? { a } else { yes };
    let b = if b.is_truthy()? { b } else { yes };
    let no = intern!(py, "no");
    Ok(no.as_any().eq(a)?
        || intern!(py, "not_right").as_any().eq(a)?
        || intern!(py, "only_left").as_any().eq(a)?
        || no.as_any().eq(b)?
        || intern!(py, "not_left").as_any().eq(b)?
        || intern!(py, "only_right").as_any().eq(b)?)
}

fn lookup<'py>(tags: &Obj<'py>, k: &Obj<'py>) -> PyResult<Obj<'py>> {
    if let Ok(d) = tags.cast_exact::<PyDict>() {
        return Ok(d
            .get_item(k)?
            .unwrap_or_else(|| tags.py().None().into_bound(tags.py())));
    }
    tags.call_method1(intern!(tags.py(), "get"), (k,))
}

#[pyfunction]
pub(super) fn mk_bus_flags<'py>(
    cx: &Ctx<'py>,
    osm: &Obj<'py>,
    n: &Obj<'py>,
    keys: &Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    for key in keys.iter() {
        let vals = cx.call_method1(intern!(py, "_vals"), (lookup(osm, &key)?,))?;
        if !vals.is_none() && vals.len()?.into_bound_py_any(py)?.eq(n)? {
            let flags = PyList::empty(py);
            for v in vals.try_iter()? {
                let value = v?;
                let word = match value.cast_exact::<PyString>() {
                    Ok(s)
                        if s.to_str().is_ok_and(|t| {
                            t.is_ascii() && !t.bytes().any(|b| b.is_ascii_uppercase())
                        }) =>
                    {
                        value
                    }
                    _ => value.call_method0(intern!(py, "lower"))?,
                };
                flags.append(cx.getattr(intern!(py, "_BUS_LANE"))?.contains(word)?)?;
            }
            return Ok(flags.into_any());
        }
    }
    Ok(py.None().into_bound(py))
}

#[pyfunction]
pub(super) fn mk_bus_boundary<'py>(
    cx: &Ctx<'py>,
    flags: &Obj<'py>,
    a: &Obj<'py>,
    b: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if !flags.is_none() && flags.get_item(a)?.is_truthy()? != flags.get_item(b)?.is_truthy()? {
        return Ok(intern!(py, "bus").clone().into_any());
    }
    false.into_bound_py_any(py)
}

fn unpack<'py, const N: usize>(obj: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let mut it = obj.try_iter().map_err(|e| {
        if e.is_instance_of::<PyTypeError>(obj.py()) {
            PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                obj.get_type()
                    .name()
                    .map(|s| s.to_string())
                    .unwrap_or_default()
            ))
        } else {
            e
        }
    })?;
    let mut values = Vec::with_capacity(N);
    for k in 0..N {
        let Some(val) = it.next() else {
            return Err(PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {k})"
            )));
        };
        values.push(val?);
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(values.try_into().unwrap())
}

fn lane_tags<'py>(osm: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    // Common OSM rows contain only string keys and nonempty string values.
    // Copy those in one operation. Iterate through the mapping protocol for
    // other inputs, including rows with a custom comparison or missing tag.
    if let Ok(d) = osm.cast_exact::<PyDict>() {
        if d.iter().all(|(k, v)| {
            k.is_exact_instance_of::<PyString>()
                && v.is_exact_instance_of::<PyString>()
                && v.is_truthy().unwrap_or(false)
        }) {
            return d.copy();
        }
    }
    let out = PyDict::new(osm.py());
    if osm.is_truthy()? {
        for row in osm.call_method0(intern!(osm.py(), "items"))?.try_iter()? {
            let [k, v] = unpack(&row?)?;
            if !missing(&v)? {
                out.set_item(k, v)?;
            }
        }
    }
    Ok(out)
}

fn width<'py>(drive: &Obj<'py>, n: &Obj<'py>) -> PyResult<Obj<'py>> {
    let one = 1.into_bound_py_any(n.py())?;
    drive.div(if one.gt(n)? { &one } else { n })
}

// The map's total outranks geometry. Only add up the directional counts
// if the other sources supply no usable total and both directions exist.
fn total_lanes<'py>(rl: &Ctx<'py>, tags: &Obj<'py>, lanes: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = rl.py();
    let count = |key: &Bound<'py, PyString>| {
        rl.call_method1(intern!(py, "count"), (lookup(tags, key.as_any())?,))
    };
    let f = count(intern!(py, "lanes:forward"))?;
    let b = count(intern!(py, "lanes:backward"))?;
    let total = count(intern!(py, "lanes"))?;
    if total.is_truthy()? {
        return Ok(total);
    }
    let geometry = lanes.is_truthy()? && lanes.ge(2)?;
    if geometry && lanes.is_truthy()? {
        return Ok(lanes.clone());
    }
    if f.is_truthy()? && b.is_truthy()? {
        let through = f.add(b)?;
        let turn = rl.call_method1(
            intern!(py, "count"),
            (lookup(tags, intern!(py, "lanes:both_ways").as_any())?, 0),
        )?;
        return if turn.is_truthy()? {
            through.add(turn)
        } else {
            through.add(0)
        };
    }
    Ok(py.None().into_bound(py))
}

struct Side<'py> {
    lanes: Obj<'py>,
    change: Obj<'py>,
    bus: Obj<'py>,
}

impl<'py> Side<'py> {
    fn boundary(&self, cx: &Ctx<'py>, a: &Obj<'py>, b: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = cx.py();
        if !self.change.is_none() && self.change.len()?.into_bound_py_any(py)?.eq(&self.lanes)? {
            let solid = cx.call_method1(
                intern!(py, "_no_change"),
                (self.change.get_item(a)?, self.change.get_item(b)?),
            )?;
            if solid.is_truthy()? {
                return Ok(solid);
            }
        }
        cx.call_method1(intern!(py, "_bus_boundary"), (&self.bus, a, b))
    }

    fn append(
        &self,
        cx: &Ctx<'py>,
        lines: &Bound<'py, PyList>,
        edge: &Obj<'py>,
        lw: &Obj<'py>,
        reverse: bool,
    ) -> PyResult<()> {
        let py = cx.py();
        let count = self.lanes.extract::<isize>()?;
        for k in 1..count {
            let off = edge.sub(k.into_bound_py_any(py)?.mul(lw)?)?;
            let b = if reverse {
                self.lanes.sub(k)?
            } else {
                k.into_bound_py_any(py)?
            };
            let how = self.boundary(cx, &b.sub(1)?, &b)?;
            lines.append((off, intern!(py, "lane"), how))?;
        }
        Ok(())
    }
}

#[pyfunction]
pub(super) fn mk_lane_plan<'py>(
    cx: &Ctx<'py>,
    osm: &Obj<'py>,
    two_way: &Obj<'py>,
    drive: &Obj<'py>,
    lanes: &Obj<'py>,
    left_hand: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let tags = lane_tags(osm)?;
    if tags.is_empty() {
        return Ok(py.None().into_bound(py));
    }
    let out = PyList::empty(py);
    let bus = intern!(py, "bus:lanes");
    let psv = intern!(py, "psv:lanes");
    let vals = |key: &Bound<'py, PyString>| {
        cx.call_method1(
            intern!(py, "_vals"),
            (lookup(tags.as_any(), key.as_any())?,),
        )
    };
    if !two_way.is_truthy()? {
        let side = Side {
            lanes: lanes.clone(),
            change: vals(intern!(py, "change:lanes"))?,
            bus: cx.call_method1(intern!(py, "_bus_flags"), (&tags, lanes, bus, psv))?,
        };
        let lw = width(drive, lanes)?;
        let count = match lanes.extract::<isize>() {
            Err(e)
                if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(py) && lanes.lt(1)? =>
            {
                0
            }
            r => r?,
        };
        for k in 1..count {
            let how = side.boundary(
                cx,
                &(k - 1).into_bound_py_any(py)?,
                &k.into_bound_py_any(py)?,
            )?;
            let off = drive.div(2)?.sub(k.into_bound_py_any(py)?.mul(&lw)?)?;
            out.append((off, intern!(py, "lane"), how))?;
        }
        return Ok(out.into_any());
    }
    let rl = PyModule::import(py, intern!(py, "roadlanes"))?;
    let total = total_lanes(&rl, tags.as_any(), lanes)?;
    if !total.is_truthy()? || total.lt(2)? {
        return Ok(py.None().into_bound(py));
    }
    let parts = rl.call_method1(intern!(py, "directions"), (total, &tags))?;
    let [fwd, bwd, both] = if let Ok(t) = parts.cast_exact::<PyTuple>() {
        if t.len() == 3 {
            [t.get_item(0)?, t.get_item(1)?, t.get_item(2)?]
        } else {
            unpack(&parts)?
        }
    } else {
        unpack(&parts)?
    };
    let lw = width(drive, &fwd.add(&bwd)?.add(&both)?)?;
    let (left, right) = if left_hand.is_truthy()? {
        (fwd, bwd)
    } else {
        (bwd, fwd)
    };
    let edge = drive.div(2)?;
    let forward = (
        intern!(py, "change:lanes:forward"),
        intern!(py, "bus:lanes:forward"),
        intern!(py, "psv:lanes:forward"),
    );
    let backward = (
        intern!(py, "change:lanes:backward"),
        intern!(py, "bus:lanes:backward"),
        intern!(py, "psv:lanes:backward"),
    );
    let (a, b) = if left_hand.is_truthy()? {
        (forward, backward)
    } else {
        (backward, forward)
    };
    let change_l = vals(a.0)?;
    let change_r = vals(b.0)?;
    let left = Side {
        bus: cx.call_method1(
            intern!(py, "_bus_flags"),
            (&tags, &left, a.1, a.2, bus, psv),
        )?,
        lanes: left,
        change: change_l,
    };
    let right = Side {
        bus: cx.call_method1(
            intern!(py, "_bus_flags"),
            (&tags, &right, b.1, b.2, bus, psv),
        )?,
        lanes: right,
        change: change_r,
    };

    // Left-side tags follow travel order, opposite the paint's offset order.
    left.append(cx, &out, &edge, &lw, true)?;
    let centre = edge.sub(left.lanes.mul(&lw)?)?;
    let pass = lookup(tags.as_any(), intern!(py, "overtaking").as_any())?;
    let no = intern!(py, "no");
    let no_pass = pass.eq(no)?;
    if both.is_truthy()? {
        let role = intern!(py, "twltl");
        out.append((&centre, role, 1))?;
        out.append((centre.sub(both.mul(&lw)?)?, role, -1))?;
    } else {
        let pf = tags
            .get_item(intern!(py, "overtaking:forward"))?
            .unwrap_or_else(|| pass.clone());
        let pb = tags
            .get_item(intern!(py, "overtaking:backward"))?
            .unwrap_or(pass);
        let how = if no_pass || (pf.eq(no)? && pb.eq(no)?) {
            intern!(py, "double").clone().into_any()
        } else if pf.eq(no)? {
            intern!(py, "solid_right").clone().into_any()
        } else if pb.eq(no)? {
            intern!(py, "solid_left").clone().into_any()
        } else {
            py.None().into_bound(py)
        };
        out.append((&centre, intern!(py, "centre"), how))?;
    }
    let right_edge = centre.sub(both.mul(&lw)?)?;
    right.append(cx, &out, &right_edge, &lw, false)?;
    Ok(out.into_any())
}
