//! Turn-lane arrows and M20 markings. Keep the road kernels' arithmetic order.
use crate::dm::Dm;
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    intern,
    prelude::*,
    types::{IntoPyDict, PyDict, PyFloat, PyInt, PyList, PySlice, PyTuple},
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;
type Context<'py> = Bound<'py, PyModule>;

fn as_f64<'py>(np: &Obj<'py>, obj: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = np.py();
    np.call_method1(
        intern!(py, "asarray"),
        (obj, np.getattr(intern!(py, "float64"))?),
    )
}

// Keep subclasses, unusual shapes and exceptional arithmetic on the NumPy protocol.
fn array<const N: usize>(obj: &Obj<'_>) -> Option<[f64; N]> {
    let a = obj.cast_exact::<PyArray1<f64>>().ok()?;
    if !a.is_aligned() {
        return None;
    }
    let a = a.try_readonly().ok()?;
    let values = a.as_slice().ok()?;
    if values.iter().all(|x| x.abs() < 1e100) {
        values.try_into().ok()
    } else {
        None
    }
}

fn m20_polygon<'py>(
    np: &Obj<'py>,
    tip: &Obj<'py>,
    t: &Obj<'py>,
    normal: &Obj<'py>,
    lane: f64,
    points: &[(f64, f64)],
) -> PyResult<Obj<'py>> {
    let py = np.py();
    if let (Some(origin), Some(direction)) = (array::<2>(tip), array::<2>(t)) {
        let poly = PyArray2::<f64>::zeros(py, [points.len(), 3], false);
        {
            let mut w = poly.readwrite();
            let mut a = w.as_array_mut();
            for (i, &(x, y)) in points.iter().enumerate() {
                a[[i, 0]] = origin[0] + direction[0] * (x - 7.5) + (-direction[1]) * (y - lane);
                a[[i, 1]] = origin[1] + direction[1] * (x - 7.5) + direction[0] * (y - lane);
            }
        }
        return Ok(poly.into_any());
    }
    // Retain ndarray broadcasting for non-vector inputs.
    let xy = PyList::empty(py);
    for &(x, y) in points {
        xy.append(tip.add(t.mul(x - 7.5)?)?.add(normal.mul(y - lane)?)?)?;
    }
    np.getattr("c_")?.get_item((
        np.call_method1("array", (xy,))?,
        np.call_method1("zeros", (points.len(),))?,
    ))
}

#[pyfunction]
pub(super) fn mk_m20<'py>(
    cx: &Context<'py>,
    tip: &Obj<'py>,
    t: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let xy = py.get_type::<PySlice>().call1((2,))?;
    let tip = as_f64(&np, tip)?.get_item(&xy)?;
    let t = as_f64(&np, t)?.get_item(&xy)?;
    let n = np.call_method1("array", ((t.get_item(1)?.neg()?, t.get_item(0)?),))?;
    let shaft = cx.getattr("M20_SHAFT")?.extract::<Vec<(f64, f64)>>()?;
    let lane = cx.getattr("M20_LANE_M")?.extract()?;
    let out = PyList::empty(py);
    let place = |points: &[(f64, f64)]| out.append(m20_polygon(&np, &tip, &t, &n, lane, points)?);
    for edge in shaft.windows(2) {
        let ((x, y), (u, v)) = (edge[0], edge[1]);
        place(&[(x, y + 0.15), (u, v + 0.15), (u, v - 0.15), (x, y - 0.15)])?;
    }
    place(&cx.getattr("M20_HEAD")?.extract::<Vec<(f64, f64)>>()?)?;
    Ok(out)
}

fn classify(tag: &str) -> Option<&'static str> {
    let mut kind = None;
    for v in tag.split(';') {
        match v {
            "through" => return Some("through"),
            "left" | "slight_left" | "sharp_left" => kind = Some("left"),
            "right" | "slight_right" | "sharp_right" if kind.is_none() => kind = Some("right"),
            _ => {}
        }
    }
    kind
}

#[pyfunction]
pub(super) fn mk_arrow_kind(cx: &Context<'_>, token: &Obj<'_>) -> PyResult<Option<&'static str>> {
    let s = token.str()?;
    if let Ok(tag) = s.to_str() {
        return Ok(classify(tag));
    }
    // Surrogate codepoints cannot match a tag. Keep other tokens in the same string.
    let vals = s.call_method1(intern!(cx.py(), "split"), (";",))?;
    for (tag, result) in [
        ("through", "through"),
        ("left", "left"),
        ("slight_left", "left"),
        ("sharp_left", "left"),
        ("right", "right"),
        ("slight_right", "right"),
        ("sharp_right", "right"),
    ] {
        if vals.contains(tag)? {
            return Ok(Some(result));
        }
    }
    Ok(None)
}

// The offset kernel yields contiguous f64 points. One cumulative-distance array
// replaces diff, separate segment lengths and concatenation. Search on the left
// so a station on a corner keeps the incoming tangent, even at duplicate points.
fn point64<'py>(line: &Obj<'py>, d: &Obj<'py>) -> Option<PyResult<Obj<'py>>> {
    if !(d.is_exact_instance_of::<PyFloat>() || d.is_exact_instance_of::<PyInt>()) {
        return None;
    }
    let distance = d.extract::<f64>().ok()?;
    let points = line.cast_exact::<PyArray2<f64>>().ok()?;
    let cols = points.shape()[1];
    if !(2..=3).contains(&cols)
        || !points.is_aligned()
        || !points.is_c_contiguous()
        || distance.abs() > 1e100
        || !distance.is_finite()
    {
        return None;
    }
    let read = points.try_readonly().ok()?;
    let p = read.as_slice().ok()?;
    if p.len() < 2 * cols || p.iter().any(|x| x.abs() > 1e100 || !x.is_finite()) {
        return None;
    }
    let mut stations = Vec::with_capacity(p.len() / cols);
    let mut total = 0.;
    stations.push(total);
    let length = |j: usize| (p[j + cols] - p[j]).dhypot(p[j + cols + 1] - p[j + 1]);
    for j in (0..p.len() - cols).step_by(cols) {
        total += length(j);
        stations.push(total);
    }
    let at = total - distance;
    let py = line.py();
    if at < 2. {
        return Some(Ok(py.None().into_bound(py)));
    }
    let j = stations
        .partition_point(|x| *x < at)
        .saturating_sub(1)
        .min(stations.len() - 2);
    let i = j * cols;
    let denom = length(i).max(1e-9);
    let f = (at - stations[j]) / denom;
    let mut xyz = [0.; 3];
    let mut t = [0.; 2];
    for k in 0..cols {
        let delta = p[i + cols + k] - p[i + k];
        xyz[k] = p[i + k] + f * delta;
        if k < 2 {
            t[k] = delta / denom;
        }
    }
    drop(read);
    Some(
        (
            PyArray1::from_slice(py, &xyz[..cols]),
            PyArray1::from_slice(py, &t),
        )
            .into_bound_py_any(py),
    )
}

#[pyfunction]
pub(super) fn mk_point_back<'py>(
    cx: &Context<'py>,
    line: &Obj<'py>,
    d: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if let Some(result) = point64(line, d) {
        return result;
    }
    // For other numeric types honour NumPy's promotion and accumulation rules.
    let py = cx.py();
    let np = cx.getattr("np")?;
    let xy = py.get_type::<PySlice>().call1((2,))?;
    let deltas = np
        .call_method(
            "diff",
            (line.get_item((PySlice::full(py), &xy))?,),
            Some(&[("axis", 0)].into_py_dict(py)?),
        )?
        .getattr("T")?;
    let seg = cx.getattr("dnp")?.getattr("hypot")?.call1(PyTuple::new(
        py,
        deltas.try_iter()?.collect::<PyResult<Vec<_>>>()?,
    )?)?;
    let s = np
        .getattr("r_")?
        .get_item((0., np.call_method1("cumsum", (&seg,))?))?;
    let at = s.get_item(-1)?.sub(d)?;
    if at.lt(2.)? {
        return Ok(py.None().into_bound(py));
    }
    let index = np.call_method1("searchsorted", (&s, &at))?.sub(1)?;
    let j = np
        .call_method1("clip", (index, 0, seg.len()? as isize - 1))?
        .extract::<isize>()?;
    let denominator = || -> PyResult<Obj<'py>> {
        let v = seg.get_item(j)?;
        if v.lt(1e-9)? {
            1e-9f64.into_bound_py_any(py)
        } else {
            Ok(v)
        }
    };
    let f = at.sub(s.get_item(j)?)?.div(denominator()?)?;
    let p = line
        .get_item(j)?
        .add(f.mul(line.get_item(j + 1)?.sub(line.get_item(j)?)?)?)?;
    let t = line
        .get_item((j + 1, &xy))?
        .sub(line.get_item((j, &xy))?)?
        .div(denominator()?)?;
    (p, t).into_bound_py_any(py)
}

fn split_tag<'py>(v: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = v.py();
    v.str()?
        .call_method1(intern!(py, "split"), (intern!(py, "|"),))
}
fn lane_number<'py>(
    cx: &Context<'py>,
    osm: &Obj<'py>,
    count: Option<usize>,
    key: &str,
    default: impl FnOnce() -> PyResult<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if let Some(n) = count {
        return n.into_bound_py_any(py);
    }
    let count = cx.call_method1(
        intern!(py, "_count"),
        (osm.call_method1(intern!(py, "get"), (key,))?,),
    )?;
    if count.is_truthy()? {
        return Ok(count);
    }
    let n = default()?;
    if n.gt(1)? {
        Ok(n)
    } else {
        1.into_bound_py_any(py)
    }
}

struct ArrowPlan<'py> {
    value: Obj<'py>,
    offsets: Vec<Obj<'py>>,
    along: bool,
}

#[pyfunction]
pub(super) fn mk_arrows<'py>(
    cx: &Context<'py>,
    osm: &Obj<'py>,
    pts: &Obj<'py>,
    two_way: &Obj<'py>,
    drive: &Obj<'py>,
    lanes: &Obj<'py>,
    left_hand: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let tags = if osm.is_truthy()? {
        osm.clone()
    } else {
        PyDict::new(py).into_any()
    };
    let roads = PyModule::import(py, intern!(py, "roads"))?;
    let out = PyList::empty(py);
    let mut plan = Vec::with_capacity(2);
    let mut add = |value: Obj<'py>,
                   n: usize,
                   along: bool,
                   origin: &Obj<'py>,
                   width: &Obj<'py>|
     -> PyResult<()> {
        let mut offsets = Vec::with_capacity(n);
        for k in 0..n {
            let delta = PyFloat::new(py, k as f64 + 0.5).as_any().mul(width)?;
            offsets.push(if along {
                origin.sub(delta)?
            } else {
                origin.add(delta)?
            });
        }
        plan.push(ArrowPlan {
            value,
            offsets,
            along,
        });
        Ok(())
    };
    let get = |k: &str| tags.call_method1(intern!(py, "get"), (k,));
    if !two_way.is_truthy()? {
        let v = get("turn:lanes")?;
        if v.is_truthy()? {
            let n = split_tag(&v)?.len()?;
            let width = drive.div(n.max(1))?;
            add(v, n, true, &drive.div(2)?, &width)?;
        }
    } else {
        let fw = get("turn:lanes:forward")?;
        let bw = get("turn:lanes:backward")?;
        // Read both turn tags before consulting the ordinary lane-count fields.
        let turn_count = |value: &Obj<'py>| -> PyResult<Option<usize>> {
            if value.is_truthy()? {
                Ok(Some(split_tag(value)?.len()?))
            } else {
                Ok(None)
            }
        };
        let nf = turn_count(&fw)?;
        let nb = turn_count(&bw)?;
        let f = lane_number(cx, &tags, nf, "lanes:forward", || lanes.floor_div(2))?;
        let b = lane_number(cx, &tags, nb, "lanes:backward", || lanes.sub(&f))?;
        let count = cx.call_method1(intern!(py, "_count"), (get("lanes:both_ways")?,))?;
        let both = if count.is_truthy()? {
            count
        } else {
            0.into_bound_py_any(py)?
        };
        let n = f.add(&b)?.add(&both)?;
        let width = if n.lt(1)? {
            drive.div(1)?
        } else {
            drive.div(n)?
        };
        if !left_hand.is_truthy()? {
            let left = drive.div(2)?.sub(b.mul(&width)?)?;
            let right = left.sub(both.mul(&width)?)?;
            if fw.is_truthy()? {
                add(fw, f.extract()?, true, &right, &width)?;
            }
            if bw.is_truthy()? {
                add(bw, b.extract()?, false, &left, &width)?;
            }
        } else {
            if fw.is_truthy()? {
                add(fw, f.extract()?, true, &drive.div(2)?, &width)?;
            }
            if bw.is_truthy()? {
                add(bw, b.extract()?, false, &drive.neg()?.div(2)?, &width)?;
            }
        }
    }
    for row in plan {
        let tokens = split_tag(&row.value)?;
        let mut kinds = Vec::with_capacity(row.offsets.len());
        for token in tokens.try_iter()? {
            kinds.push(cx.call_method1(intern!(py, "_arrow_kind"), (token?,))?);
        }
        if tokens.len()? != row.offsets.len() {
            continue;
        }
        let mut turn = false;
        for k in &kinds {
            if k.eq(intern!(py, "left"))? || k.eq(intern!(py, "right"))? {
                turn = true;
                break;
            }
        }
        if !turn {
            continue;
        }
        for (kind, offset) in kinds.into_iter().zip(row.offsets) {
            if kind.is_none() {
                continue;
            }
            let mut line = roads.call_method1(intern!(py, "offset_polyline"), (pts, offset))?;
            if !row.along {
                let rev = py.get_type::<PySlice>().call1((py.None(), py.None(), -1))?;
                line = line.get_item(rev)?.call_method0(intern!(py, "copy"))?;
            }
            for d in cx.getattr(intern!(py, "ARROW_AT_M"))?.try_iter()? {
                let got = cx.call_method1(intern!(py, "_point_back"), (&line, d?))?;
                if !got.is_none() {
                    out.append((got.get_item(0)?, got.get_item(1)?, &kind))?;
                }
            }
        }
    }
    Ok(out)
}

fn matrix<'py, const C: usize>(py: Python<'py>, rows: &[[f64; C]]) -> Obj<'py> {
    let a = PyArray2::<f64>::zeros(py, [rows.len(), C], false);
    for (to, &from) in a
        .readwrite()
        .as_array_mut()
        .iter_mut()
        .zip(rows.iter().flatten())
    {
        *to = from;
    }
    a.into_any()
}

#[pyfunction]
pub(super) fn mk_arrow_quad<'py>(
    cx: &Context<'py>,
    centre: &Obj<'py>,
    t: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let (length, width) = cx
        .getattr(intern!(py, "ARROW_CELL_M"))?
        .extract::<(f64, f64)>()?;
    let np = cx.getattr(intern!(py, "np"))?;
    let corners = if let (Some(c), Some([x, y])) = (array::<3>(centre), array::<2>(t)) {
        let f = [x * length / 2., y * length / 2., 0.];
        let side = [-y * width / 2., x * width / 2., 0.];
        let mut xyz = [[0.; 3]; 4];
        for i in 0..3 {
            xyz[0][i] = c[i] + f[i] + side[i];
            xyz[1][i] = c[i] + f[i] - side[i];
            xyz[2][i] = c[i] - f[i] - side[i];
            xyz[3][i] = c[i] - f[i] + side[i];
        }
        matrix(py, &xyz)
    } else {
        let n = np.call_method1("array", ((t.get_item(1)?.neg()?, t.get_item(0)?),))?;
        let c = as_f64(&np, centre)?;
        let f = np.getattr("r_")?.get_item((t.mul(length)?.div(2)?, 0.))?;
        let s = np.getattr("r_")?.get_item((n.mul(width)?.div(2)?, 0.))?;
        np.call_method1(
            "stack",
            ((
                c.add(&f)?.add(&s)?,
                c.add(&f)?.sub(&s)?,
                c.sub(&f)?.sub(&s)?,
                c.sub(&f)?.add(&s)?,
            ),),
        )?
    };
    let (u, v) = cx
        .getattr(intern!(py, "ARROW_CELLS"))?
        .get_item(kind)?
        .extract::<(f64, f64)>()?;
    // The decal sheet's top edge is at the tip and V increases upwards.
    let top = 1. - v;
    let bottom = top - 0.25;
    let uv = matrix(
        py,
        &[[u, top], [u + 0.25, top], [u + 0.25, bottom], [u, bottom]],
    );
    (corners, uv).into_bound_py_any(py)
}
