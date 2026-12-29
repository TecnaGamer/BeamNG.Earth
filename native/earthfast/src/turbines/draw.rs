//! Read the mapped turbine columns in file order. Sample terrain once, only
//! for features that survive tile ownership and land-cover filtering.
use numpy::{Element, PyArray1, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::PyException,
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PyString, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

fn column<'py, T: Element>(
    data: &Bound<'py, PyDict>,
    key: &str,
    n: usize,
) -> Option<Bound<'py, PyArray1<T>>> {
    let a = data
        .get_item(key)
        .ok()??
        .cast_into_exact::<PyArray1<T>>()
        .ok()?;
    (a.is_c_contiguous() && a.is_aligned() && a.shape()[0] == n).then_some(a)
}

fn tags(py: Python<'_>, lengths: [f64; 3]) -> PyResult<Bound<'_, PyDict>> {
    let tags = PyDict::new(py);
    for (key, v) in [
        intern!(py, "height"),
        intern!(py, "height:hub"),
        intern!(py, "rotor:diameter"),
    ]
    .into_iter()
    .zip(lengths)
    {
        if v.is_finite() && v > 0. {
            tags.set_item(key, PyFloat::new(py, v).str()?)?;
        }
    }
    Ok(tags)
}

// The verified index is finite and sorted by latitude, with a fixed schema.
// Gather only the matching offsets. This avoids a mask for every longitude
// in a latitude band, and never creates scalar objects for rejected records.
fn mapped<'py>(
    cx: &Module<'py>,
    data: &Obj<'py>,
    bounds: [&Obj<'py>; 4],
) -> Option<PyResult<Bound<'py, PyTuple>>> {
    let py = cx.py();
    let mut b = [0.; 4];
    for (x, v) in b.iter_mut().zip(bounds) {
        if v.is_exact_instance_of::<PyFloat>() {
            *x = v.extract().ok()?;
        } else if v.is_exact_instance_of::<PyInt>() {
            *x = f64::from(v.extract::<i32>().ok()?);
        } else {
            return None;
        }
    }
    let [s, w, n, e] = b;
    if !b.iter().all(|v| v.is_finite()) {
        return None;
    }
    let data = data.cast_exact::<PyDict>().ok()?;
    let count = data
        .get_item("lat")
        .ok()??
        .cast_exact::<PyArray1<f64>>()
        .ok()?
        .shape()[0];
    let la = column::<f64>(data, "lat", count)?;
    let lo = column::<f64>(data, "lon", count)?;
    let hit = {
        let la = la.try_readonly().ok()?;
        let lo = lo.try_readonly().ok()?;
        let la = la.as_slice().ok()?;
        let lo = lo.as_slice().ok()?;
        let start = la.partition_point(|&x| x < s);
        let end = la.partition_point(|&x| x <= n);
        (start..end)
            .filter(|&k| {
                let x = lo[k];
                let inside = if w <= e {
                    w <= x && x <= e
                } else {
                    x >= w || x <= e
                };
                inside || (w == -180. && x == 180.) || (e == 180. && x == -180.)
            })
            .collect::<Vec<_>>()
    };
    if hit.is_empty() {
        return Some(Ok(PyTuple::empty(py)));
    }
    let ids = column::<i64>(data, "osm_id", count)?;
    let kinds = column::<u8>(data, "osm_type", count)?;
    let h = column::<f32>(data, "height", count)?;
    let hub = column::<f32>(data, "hub_height", count)?;
    let rotor = column::<f32>(data, "rotor_diameter", count)?;
    let (la, lo, ids, kinds, h, hub, rotor) = (
        la.try_readonly().ok()?,
        lo.try_readonly().ok()?,
        ids.try_readonly().ok()?,
        kinds.try_readonly().ok()?,
        h.try_readonly().ok()?,
        hub.try_readonly().ok()?,
        rotor.try_readonly().ok()?,
    );
    // Take a value copy before constructing each Python record. Do not keep
    // slice references alive over callbacks.
    Some((|| {
        let mut out = Vec::with_capacity(hit.len());
        for k in hit {
            let lengths = [
                h.as_slice()?[k] as f64,
                hub.as_slice()?[k] as f64,
                rotor.as_slice()?[k] as f64,
            ];
            let kind = if kinds.as_slice()?[k] == 0 {
                "node"
            } else {
                "way"
            };
            let id = format!("osm:{kind}:{}", ids.as_slice()?[k]);
            let lat = la.as_slice()?[k];
            let lon = lo.as_slice()?[k];
            out.push(cx.call_method1(
                intern!(py, "Turbine"),
                (id, lat, lon, tags(py, lengths)?, 0),
            )?);
        }
        PyTuple::new(py, out)
    })())
}

// Preserve NumPy's input conversions, mixed dtypes, and error order when
// the supplied columns or scalar bounds differ from the mapped schema.
fn select<'py>(
    cx: &Module<'py>,
    data: &Obj<'py>,
    [s, w, n, e]: [&Obj<'py>; 4],
) -> PyResult<Bound<'py, PyTuple>> {
    let py = cx.py();
    let np = cx.getattr("np")?;
    let int = py.get_type::<PyInt>();
    let float = py.get_type::<PyFloat>();
    let search = |v: &Obj<'py>, side: &str| {
        let kw = PyDict::new(py);
        kw.set_item("side", side)?;
        int.call1((np.call_method("searchsorted", (data.get_item("lat")?, v), Some(&kw))?,))
    };
    let i = search(s, "left")?;
    let j = search(n, "right")?;
    let slice = py.import("builtins")?.getattr("slice")?.call1((&i, &j))?;
    let lon = data.get_item("lon")?.get_item(slice)?;
    let ordinary = w.le(e)?;
    let west = lon.rich_compare(w, CompareOp::Ge)?;
    let east = lon.rich_compare(e, CompareOp::Le)?;
    let mut hit = if ordinary {
        west.bitand(east)?
    } else {
        west.bitor(east)?
    };
    if w.eq(-180)? {
        hit = hit.bitor(lon.rich_compare(180, CompareOp::Eq)?)?;
    }
    if e.eq(180)? {
        hit = hit.bitor(lon.rich_compare(-180, CompareOp::Eq)?)?;
    }
    let mut out = Vec::new();
    for k in np.call_method1("flatnonzero", (hit,))?.add(i)?.try_iter()? {
        let k = k?;
        let read = |key: &str| data.get_item(key)?.get_item(&k);
        let get = |key: &str| float.call1((read(key)?,));
        let lengths = [
            get("height")?.extract()?,
            get("hub_height")?.extract()?,
            get("rotor_diameter")?.extract()?,
        ];
        let tags = tags(py, lengths)?;
        let kind = if read("osm_type")?.eq(0)? {
            "node"
        } else {
            "way"
        };
        let id = int.call1((read("osm_id")?,))?.str()?;
        out.push(cx.call_method1(
            "Turbine",
            (
                format!("osm:{kind}:{id}"),
                get("lat")?,
                get("lon")?,
                tags,
                0,
            ),
        )?);
    }
    PyTuple::new(py, out)
}

#[pyfunction]
pub(super) fn wt_near<'py>(
    cx: &Module<'py>,
    s: &Obj<'py>,
    w: &Obj<'py>,
    n: &Obj<'py>,
    e: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = cx.py();
    let lock = cx.getattr(intern!(py, "_index_lock"))?;
    lock.call_method0(intern!(py, "__enter__"))?;
    let result = cx.call_method0(intern!(py, "_index"));
    match &result {
        Ok(_) => lock.call_method1(intern!(py, "__exit__"), (py.None(), py.None(), py.None()))?,
        Err(err) => lock.call_method1(
            "__exit__",
            (err.get_type(py), err.value(py), err.traceback(py)),
        )?,
    };
    let data = result?;
    if !data.is_none() {
        let bounds = [s, w, n, e];
        return mapped(cx, &data, bounds).unwrap_or_else(|| select(cx, &data, bounds));
    }
    // The verified Happy Jack snapshot is still used when the global data
    // is missing. Its historical endpoint test has no ±180 aliases.
    let mut out = Vec::new();
    for t in cx.call_method0("_load")?.try_iter()? {
        let t = t?;
        let lat = t.getattr("lat")?;
        if !s.le(&lat)? || !lat.le(n)? {
            continue;
        }
        let keep = if w.le(e)? {
            let lon = t.getattr("lon")?;
            w.le(&lon)? && lon.le(e)?
        } else {
            t.getattr("lon")?.ge(w)? || t.getattr("lon")?.le(e)?
        };
        if keep {
            out.push(t);
        }
    }
    PyTuple::new(py, out)
}

fn coords<'py>(np: &Obj<'py>, features: &Obj<'py>, typed: bool) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = np.py();
    let extract = |name: &Bound<'py, PyString>| {
        let values = PyList::empty(py);
        for t in features.try_iter()? {
            values.append(t?.getattr(name)?)?;
        }
        if typed {
            np.call_method1(
                intern!(py, "array"),
                (values, np.getattr(intern!(py, "float64"))?),
            )
        } else {
            np.call_method1(intern!(py, "array"), (values,))
        }
    };
    Ok((extract(intern!(py, "lat"))?, extract(intern!(py, "lon"))?))
}

/// The features' (lat, lon) arrays for windturbines.rows_for_features' terrain sample; None without features.
#[pyfunction]
pub(super) fn wt_points<'py>(
    cx: &Module<'py>,
    features: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    if !features.is_truthy()? {
        return Ok(None);
    }
    let np = cx.getattr(intern!(cx.py(), "np"))?;
    coords(&np, features, true).map(Some)
}

/// The rows of features at wt_points' (lat, lon). height: the terrain sample there, which Python takes (it may wait for
/// a download); error: what it raised, else None.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn wt_rows_for_features<'py>(
    cx: &Module<'py>,
    frame: &Obj<'py>,
    features: &Obj<'py>,
    lat: Obj<'py>,
    lon: Obj<'py>,
    height: &Obj<'py>,
    error: &Obj<'py>,
    collide: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let out = PyList::empty(py);
    let np = cx.getattr(intern!(py, "np"))?;
    let fault = || py.import("revisit")?.call_method0(intern!(py, "fault"));
    let sample = || -> PyResult<_> {
        if !error.is_none() {
            return Err(PyErr::from_value(error.clone()));
        }
        let h = np.call_method1(
            intern!(py, "asarray"),
            (height, np.getattr(intern!(py, "float64"))?),
        )?;
        let h = np.call_method1(
            intern!(py, "broadcast_to"),
            (h, lat.getattr(intern!(py, "shape"))?),
        )?;
        let valid = np.call_method1(intern!(py, "isfinite"), (&h,))?;
        if !valid.call_method0(intern!(py, "all"))?.is_truthy()? {
            fault()?;
        }
        let xyz = cx
            .getattr(intern!(py, "geotiles"))?
            .call_method1(intern!(py, "geodetic_to_world"), (frame, &lat, &lon, h))?;
        Ok((valid, xyz.get_item(0)?, xyz.get_item(1)?, xyz.get_item(2)?))
    };
    let (valid, x, y, z) = match sample() {
        Ok(value) => value,
        Err(error) if error.is_instance_of::<PyException>(py) => {
            fault()?;
            cx.getattr(intern!(py, "log"))?.call_method1(
                intern!(py, "debug"),
                ("wind turbine terrain unavailable: %s", error.value(py)),
            )?;
            return Ok(out);
        }
        Err(error) => return Err(error),
    };
    for (k, t) in features.try_iter()?.enumerate() {
        let t = t?;
        if !valid.get_item(k)?.is_truthy()?
            || cx
                .call_method1(intern!(py, "small"), (t.getattr(intern!(py, "tags"))?,))?
                .is_truthy()?
        {
            continue;
        }
        let size = cx.call_method1(
            intern!(py, "dimensions"),
            (t.getattr(intern!(py, "tags"))?,),
        )?;
        let row = PyDict::new(py);
        for key in [intern!(py, "id"), intern!(py, "lat"), intern!(py, "lon")] {
            row.set_item(key, t.getattr(key)?)?;
        }
        for (key, v) in [
            (intern!(py, "x"), &x),
            (intern!(py, "y"), &y),
            (intern!(py, "z"), &z),
        ] {
            row.set_item(key, py.get_type::<PyFloat>().call1((v.get_item(k)?,))?)?;
        }
        row.set_item(intern!(py, "yaw"), 0.)?;
        row.set_item(intern!(py, "scale"), size.get_item(intern!(py, "scale"))?)?;
        row.set_item(intern!(py, "dimensions"), size)?;
        row.set_item(
            intern!(py, "osm_version"),
            t.getattr(intern!(py, "version"))?,
        )?;
        row.set_item(intern!(py, "collide"), collide.is_truthy()?)?;
        out.append(row)?;
    }
    Ok(out)
}

fn candidates<'py>(
    cx: &Module<'py>,
    geo: &Obj<'py>,
    frame: &Obj<'py>,
    tx: &Obj<'py>,
    bbox: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if tx.hasattr(intern!(py, "gx"))? {
        let info = geo.call_method1(
            intern!(py, "info"),
            (
                tx.getattr(intern!(py, "gx"))?,
                tx.getattr(intern!(py, "gy"))?,
                tx.getattr(intern!(py, "z"))?,
            ),
        )?;
        return cx.call_method1(
            intern!(py, "near"),
            (
                info.get_item(2)?,
                info.get_item(3)?,
                info.get_item(4)?,
                info.get_item(5)?,
            ),
        );
    }
    let (x0, y0, x1, y1) = (
        bbox.get_item(0)?,
        bbox.get_item(1)?,
        bbox.get_item(2)?,
        bbox.get_item(3)?,
    );
    let mx = x0.add(&x1)?.div(2)?;
    let my = y0.add(&y1)?.div(2)?;
    let corners = PyList::empty(py);
    for (x, y) in [
        (&x0, &y0),
        (&x1, &y0),
        (&x0, &y1),
        (&x1, &y1),
        (&mx, &y0),
        (&mx, &y1),
        (&x0, &my),
        (&x1, &my),
    ] {
        let row = PyList::new(py, [x, y])?;
        row.append(0)?;
        corners.append(row)?;
    }
    let ll = geo.call_method1(intern!(py, "world_to_geodetic"), (frame, corners))?;
    let (la, lo) = (ll.get_item(0)?, ll.get_item(1)?);
    let origin = frame.getattr(intern!(py, "lon0"))?;
    let lo = origin.add(lo.sub(&origin)?.add(180)?.rem(360)?)?.sub(180)?;
    let wrap = |method: &str| {
        lo.call_method0(method)?
            .add(180)?
            .rem(360)?
            .sub(180)?
            .extract::<f64>()
    };
    cx.call_method1(
        intern!(py, "near"),
        (
            la.call_method0(intern!(py, "min"))?.extract::<f64>()? - 1e-7,
            wrap("min")?,
            la.call_method0(intern!(py, "max"))?.extract::<f64>()? + 1e-7,
            wrap("max")?,
        ),
    )
}

/// The mapped turbines this road tile owns, in the index's order.
#[pyfunction]
pub(super) fn wt_tile_owned<'py>(
    cx: &Module<'py>,
    frame: &Obj<'py>,
    tx: &Obj<'py>,
    ty: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let roads = py.import("roads")?;
    let bbox = roads.call_method1(intern!(py, "tile_bbox"), (tx, ty))?;
    let geo = cx.getattr(intern!(py, "geotiles"))?;
    let features = candidates(cx, &geo, frame, tx, &bbox)?;
    if !features.is_truthy()? {
        return Ok(PyList::empty(py));
    }
    let np = cx.getattr(intern!(py, "np"))?;
    let (lat, lon) = coords(&np, &features, false)?;
    let xyz = geo.call_method1(intern!(py, "geodetic_to_world"), (frame, lat, lon, 0.))?;
    let owns = roads.call_method1(
        intern!(py, "box_owns"),
        (bbox, xyz.get_item(0)?, xyz.get_item(1)?),
    )?;
    let owns = np.call_method1(intern!(py, "asarray"), (owns,))?;
    let owned = PyList::empty(py);
    for (t, b) in features.try_iter()?.zip(owns.try_iter()?) {
        let t = t?;
        if b?.is_truthy()? {
            owned.append(t)?;
        }
    }
    Ok(owned)
}
