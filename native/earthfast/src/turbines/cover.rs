//! Classify the five WorldCover samples at the centre and cardinal offsets.
use numpy::{PyArray1, PyArrayMethods};
use pyo3::{
    intern,
    prelude::*,
    types::{PyFloat, PyInt, PyList},
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;

/// The first class code of a plain byte array, as WorldCover tiles give it.
fn class_code(value: &Obj<'_>) -> Option<u8> {
    let codes = value.cast_exact::<PyArray1<u8>>().ok()?;
    codes.try_readonly().ok()?.get(0).copied()
}

/// The point and its four neighbours URBAN_PROBE_M away, as (lat, lon).
fn probes<'py>(
    cx: &Bound<'py, PyModule>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
) -> PyResult<[(Obj<'py>, Obj<'py>); 5]> {
    let py = cx.py();
    let dy = cx.getattr(intern!(py, "URBAN_PROBE_M"))?.div(111320.)?;
    let radians = cx
        .getattr(intern!(py, "math"))?
        .call_method1(intern!(py, "radians"), (lat,))?;
    let cos = cx
        .getattr(intern!(py, "dmath"))?
        .call_method1(intern!(py, "cos"), (radians,))?;
    if let (Ok(la), Ok(lo), Ok(d), Ok(c)) = (
        lat.cast_exact::<PyFloat>(),
        lon.cast_exact::<PyFloat>(),
        dy.cast_exact::<PyFloat>(),
        cos.cast_exact::<PyFloat>(),
    ) {
        let (la, lo, d, c) = (la.value(), lo.value(), d.value(), c.value());
        // max(0.05, cos): the first one unless the second is greater, so NaN gives 0.05.
        let dx = d / if c > 0.05 { c } else { 0.05 };
        let at = |v: f64| PyFloat::new(py, v).into_any();
        return Ok([
            (lat.clone(), lon.clone()),
            (at(la + d), lon.clone()),
            (at(la - d), lon.clone()),
            (lat.clone(), at(lo + dx)),
            (lat.clone(), at(lo - dx)),
        ]);
    }
    let dx = dy.div(if cos.gt(0.05)? {
        cos
    } else {
        0.05f64.into_bound_py_any(py)?
    })?;
    Ok([
        (lat.clone(), lon.clone()),
        (lat.add(&dy)?, lon.clone()),
        (lat.sub(&dy)?, lon.clone()),
        (lat.clone(), lon.add(&dx)?),
        (lat.clone(), lon.sub(&dx)?),
    ])
}

/// The points whose land cover windturbines.worldcover_built_fn asks for (md.cell: it may be a download).
#[pyfunction]
pub(super) fn wt_probes<'py>(
    cx: &Bound<'py, PyModule>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    PyList::new(cx.py(), probes(cx, lat, lon)?)
}

/// 1 when the land cover layer lc is built-up at (lat, lon), else 0.
#[pyfunction]
pub(super) fn wt_built_hit<'py>(
    cx: &Bound<'py, PyModule>,
    lc: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
) -> PyResult<usize> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let coord = |v: &Obj<'py>| match v.cast_exact::<PyFloat>() {
        Ok(v) => Ok(PyArray1::from_slice(py, &[v.value()]).into_any()),
        Err(_) => np.call_method1(intern!(py, "array"), (PyList::new(py, [v])?,)),
    };
    let sample = lc.getattr(intern!(py, "sample"))?;
    let value = sample.call1((coord(lon)?, coord(lat)?))?;
    let limit = cx.getattr(intern!(py, "URBAN_BUILT"))?;
    if let (Some(code), Ok(limit)) = (class_code(&value), limit.extract::<i64>()) {
        return Ok(usize::from(i64::from(code) == limit));
    }
    let code = np
        .call_method1(intern!(py, "asarray"), (value,))?
        .call_method0(intern!(py, "ravel"))?
        .get_item(0)?;
    let hit = code.rich_compare(limit, pyo3::basic::CompareOp::Eq)?;
    py.get_type::<PyInt>().call1((hit,))?.extract::<usize>()
}
