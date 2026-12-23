//! Coverage of road and station footprints and dispatch of their layer reads.
//! Return the caller's ordered cell list unchanged, including on sparse queries.
use numpy::{PyArrayDescrMethods, PyArrayDyn, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyAttributeError, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::*,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

// Most footprints are short arrays of doubles. Scan once, without two shifted
// arrays and two selection masks. Keep NumPy's reduction and casting rules
// for empty, non-finite, mixed signed-zero, non-standard or non-double inputs.
fn extent(array: &Obj<'_>, origin: Option<f64>) -> Option<(f64, f64)> {
    let a = array.cast_exact::<PyArrayDyn<f64>>().ok()?;
    if !a.is_aligned() || a.dtype().is_native_byteorder() != Some(true) {
        return None;
    }
    let a = a.try_readonly().ok()?;
    let data = a.as_slice().ok()?;
    let mut low = f64::INFINITY;
    let mut high = f64::NEG_INFINITY;
    let mut signs = 0;
    for &x in data {
        if !x.is_finite() {
            return None;
        }
        let x = match origin {
            Some(o) if x < o - 180.0 => x + 360.0,
            Some(o) if x > o + 180.0 => x - 360.0,
            _ => x,
        };
        if x == 0.0 {
            signs |= if x.is_sign_negative() { 1 } else { 2 };
        }
        low = low.min(x);
        high = high.max(x);
    }
    (!data.is_empty() && signs != 3).then_some((low, high))
}

fn host_longitudes(lon: &Obj<'_>, origin: &Obj<'_>, np: &Obj<'_>) -> PyResult<(f64, f64)> {
    let py = lon.py();
    let select = np.getattr(intern!(py, "where"))?;
    let lhs = lon.rich_compare(origin.sub(180.)?, CompareOp::Lt)?;
    let shifted = lon.add(360.)?;
    let rhs = np.call_method1(
        intern!(py, "where"),
        (
            lon.rich_compare(origin.add(180.)?, CompareOp::Gt)?,
            lon.sub(360.)?,
            lon,
        ),
    )?;
    let local = select.call1((lhs, shifted, rhs))?;
    let float = py.get_type::<PyFloat>();
    Ok((
        float
            .call1((local.call_method0(intern!(py, "min"))?,))?
            .extract()?,
        float
            .call1((local.call_method0(intern!(py, "max"))?,))?
            .extract()?,
    ))
}

#[pyfunction]
pub(super) fn cg_cells_for_coords<'py>(
    cx: &Ctx<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    origin_lon: &Obj<'py>,
    max_cells: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let lon = np.call_method1(intern!(py, "asarray"), (lon,))?;
    let native = origin_lon
        .cast_exact::<PyFloat>()
        .ok()
        .filter(|o| o.value().is_finite())
        .and_then(|o| extent(&lon, Some(o.value())));
    let (mut west, mut east) = match native {
        Some(bounds) => bounds,
        None => host_longitudes(&lon, origin_lon, &np)?,
    };
    if west < -180. {
        west += 360.;
    }
    if east > 180. {
        east -= 360.;
    }
    let bbox = cx.getattr(intern!(py, "cells_for_bbox"))?;
    let kw = PyDict::new(py);
    kw.set_item(intern!(py, "max_cells"), max_cells)?;
    let (south, north) = match extent(lat, None) {
        Some(bounds) => bounds,
        None => {
            let float = py.get_type::<PyFloat>();
            (
                float
                    .call1((np.call_method1(intern!(py, "min"), (lat,))?,))?
                    .extract::<f64>()?,
                float
                    .call1((np.call_method1(intern!(py, "max"), (lat,))?,))?
                    .extract::<f64>()?,
            )
        }
    };
    bbox.call((south, west, north, east), Some(&kw))
}

fn unpack<'py, const N: usize>(value: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let mut iter = match value.try_iter() {
        Err(err)
            if err.is_instance_of::<PyTypeError>(value.py())
                && !value.get_type().hasattr("__iter__")?
                && !value.get_type().hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                value.get_type().name()?
            )));
        }
        result => result?,
    };
    let mut out = Vec::with_capacity(N);
    for i in 0..N {
        out.push(iter.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {i})"
            ))
        })?);
    }
    if iter.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(out.try_into().unwrap())
}

#[pyfunction]
pub(super) fn cg_cells_for_frame_box<'py>(
    cx: &Ctx<'py>,
    frame: &Obj<'py>,
    bounds: &Obj<'py>,
    pad: &Obj<'py>,
    max_cells: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let [x0, y0, x1, y1] = unpack(bounds)?;
    let convert = frame.getattr(intern!(py, "enu_to_geodetic"))?;
    let array = || cx.getattr(intern!(py, "np"))?.getattr(intern!(py, "array"));
    let x = array()?.call1((PyList::new(
        py,
        [x0.sub(pad)?, x1.add(pad)?, x1.add(pad)?, x0.sub(pad)?],
    )?,))?;
    let y = array()?.call1((PyList::new(
        py,
        [y0.sub(pad)?, y0.sub(pad)?, y1.add(pad)?, y1.add(pad)?],
    )?,))?;
    let [lat, lon, _] = unpack(&convert.call1((x, y, 0.0))?)?;
    cx.getattr(intern!(py, "cells_for_coords"))?.call1((
        lat,
        lon,
        frame.getattr(intern!(py, "lon0"))?,
        max_cells,
    ))
}

fn padded<'py>(v: &Obj<'py>, pad: &Obj<'py>, min: bool) -> PyResult<Obj<'py>> {
    let py = v.py();
    let method = if min {
        intern!(py, "min")
    } else {
        intern!(py, "max")
    };
    let x = py.get_type::<PyFloat>().call1((v.call_method0(method)?,))?;
    if min {
        x.sub(pad)
    } else {
        x.add(pad)
    }
}

#[pyfunction]
pub(super) fn cg_cells_for_points<'py>(
    cx: &Ctx<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    pad_lat: &Obj<'py>,
    pad_lon: &Obj<'py>,
    z: &Obj<'py>,
    max_cells: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let flatten = |x: &Obj<'py>| {
        let np = cx.getattr(intern!(py, "np"))?;
        np.call_method1(
            intern!(py, "asarray"),
            (x, np.getattr(intern!(py, "float64"))?),
        )?
        .call_method0(intern!(py, "ravel"))
    };
    let lat = flatten(lat)?;
    let lon = flatten(lon)?;
    if !lat.getattr(intern!(py, "size"))?.is_truthy()? {
        return Ok(PyList::empty(py).into_any());
    }
    let dense = || -> PyResult<_> {
        let bbox = cx.getattr(intern!(py, "cells_for_bbox"))?;
        if let (Ok(y), Ok(x)) = (
            pad_lat.cast_exact::<PyFloat>(),
            pad_lon.cast_exact::<PyFloat>(),
        ) {
            if let (Some((s, n)), Some((w, e))) = (extent(&lat, None), extent(&lon, None)) {
                return bbox.call1((
                    s - y.value(),
                    w - x.value(),
                    n + y.value(),
                    e + x.value(),
                    z,
                    max_cells,
                ));
            }
        }
        bbox.call1((
            padded(&lat, pad_lat, true)?,
            padded(&lon, pad_lon, true)?,
            padded(&lat, pad_lat, false)?,
            padded(&lon, pad_lon, false)?,
            z,
            max_cells,
        ))
    };
    match dense() {
        // The sparse callback and host numeric operations can observe the
        // active exception. Preserve that state even if a callback raises.
        Err(cause) if cause.is_instance_of::<PyValueError>(py) => {
            let query = wrap_pyfunction!(sparse_query, py)?;
            cx.call_method1(
                intern!(py, "_cg_while_handling"),
                (cause.value(py), query, cx, lat, lon, pad_lat, pad_lon, z),
            )
        }
        result => result,
    }
}

#[pyfunction]
fn sparse_query<'py>(
    cx: &Ctx<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    pad_lat: &Obj<'py>,
    pad_lon: &Obj<'py>,
    z: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let magnitude = cx
        .getattr(intern!(py, "np"))?
        .call_method1(intern!(py, "abs"), (lat,))?;
    let limit = cx.getattr(intern!(py, "MAX_LAT"))?.add(pad_lat)?;
    let mask = magnitude.rich_compare(limit, CompareOp::Le)?;
    cx.getattr(intern!(py, "cells_near_points"))?.call1((
        lat.get_item(&mask)?,
        lon.get_item(&mask)?,
        pad_lat,
        pad_lon,
        z,
    ))
}

#[pyfunction]
pub(super) fn cg_load_cells<'py>(
    cx: &Ctx<'py>,
    md: &Obj<'py>,
    keys: &Obj<'py>,
    layers: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    match md.getattr(intern!(py, "cells")) {
        Ok(many) if !many.is_none() => {
            let batch = py.get_type::<PyList>().call1((keys,))?;
            return many.call1((batch, layers, kind));
        }
        Err(e) if !e.is_instance_of::<PyAttributeError>(py) => return Err(e),
        _ => {}
    }
    let kw = PyDict::new(py);
    kw.set_item(intern!(py, "layers"), layers)?;
    kw.set_item(intern!(py, "kind"), kind)?;
    let result = PyList::empty(py);
    for item in keys.try_iter()? {
        let key = item?;
        result.append(md.call_method(intern!(py, "cell"), (key,), Some(&kw))?)?;
    }
    Ok(result.into_any())
}
