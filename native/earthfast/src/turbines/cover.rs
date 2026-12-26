//! Classify the five WorldCover samples at the centre and cardinal offsets.
use numpy::{PyArray1, PyArrayMethods};
use pyo3::{
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList},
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

#[pyfunction]
fn built<'py>(
    cx: &Bound<'py, PyModule>,
    cells: &Obj<'py>,
    md: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let pts = probes(cx, lat, lon)?;
    let kwargs = PyDict::new(py);
    kwargs.set_item(intern!(py, "layers"), (intern!(py, "landcover"),))?;
    kwargs.set_item(intern!(py, "kind"), intern!(py, "demand"))?;
    let np = cx.getattr(intern!(py, "np"))?;
    let mut hits = 0usize;
    for (la, lo) in &pts {
        // Look the provider's method up before its arguments, as a Python call does.
        let load = md.getattr(intern!(py, "cell"))?;
        let cell = cells.call_method1(intern!(py, "cell_of"), (la, lo))?;
        let layers = load
            .call((cell,), Some(&kwargs))?
            .getattr(intern!(py, "layers"))?;
        let lc = layers.call_method1(intern!(py, "get"), (intern!(py, "landcover"),))?;
        if lc.is_none() {
            return Ok(py.None().into_bound(py));
        }
        let coord = |v: &Obj<'py>| match v.cast_exact::<PyFloat>() {
            Ok(v) => Ok(PyArray1::from_slice(py, &[v.value()]).into_any()),
            Err(_) => np.call_method1(intern!(py, "array"), (PyList::new(py, [v])?,)),
        };
        let sample = lc.getattr(intern!(py, "sample"))?;
        let value = sample.call1((coord(lo)?, coord(la)?))?;
        let limit = cx.getattr(intern!(py, "URBAN_BUILT"))?;
        if let (Some(code), Ok(limit)) = (class_code(&value), limit.extract::<i64>()) {
            hits += usize::from(i64::from(code) == limit);
            continue;
        }
        let code = np
            .call_method1(intern!(py, "asarray"), (value,))?
            .call_method0(intern!(py, "ravel"))?
            .get_item(0)?;
        let hit = code.rich_compare(limit, pyo3::basic::CompareOp::Eq)?;
        hits += py.get_type::<PyInt>().call1((hit,))?.extract::<usize>()?;
    }
    (hits * 2 > pts.len()).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn wt_worldcover_built_fn<'py>(
    cx: &Bound<'py, PyModule>,
    md: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let cells = py.import("mapcells")?;
    let check = wrap_pyfunction!(built, cx)?;
    py.import("functools")?
        .call_method1("partial", (check, cx, cells, md))
}
