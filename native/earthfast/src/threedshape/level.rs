//! Model bedding and yaw. The support threshold counts all vertices up to
//! and including a layer, rather than just vertices in a single layer.
use crate::dmmatmul::new_array;
use numpy::{
    PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PySlice},
};

type Obj<'py> = Bound<'py, PyAny>;
type Api<'py> = Bound<'py, PyModule>;

// Half-metre layers up to the 40 m lift limit need 82 counters,
// independent of vertex count and span. Keep one extra bin because the
// difference 40.5 - nextafter(0.5, 0) rounds to 40.0. A higher result
// would fall back to zmin, so heights above this window need no storage.
fn support(z: &Obj<'_>, zmin: f64, threshold: f64, cap: f64) -> Option<f64> {
    if !z.is_exact_instance_of::<PyArray1<f64>>()
        || !zmin.is_finite()
        || !threshold.is_finite()
        || cap > 40.
    {
        return None;
    }
    let a = z.extract::<PyReadonlyArray1<'_, f64>>().ok()?;
    if !a.is_aligned() {
        return None;
    }
    let first = (zmin * 2.).floor();
    let mut counts = [0usize; 82];
    for &value in a.as_array() {
        // Outside the exact integer range leave invalid casts and NumPy
        // warnings to the same array operations as for other dtypes.
        if !(value.abs() < (1u64 << 51) as f64) {
            return None;
        }
        let offset = (value * 2.).floor() - first;
        if offset < counts.len() as f64 {
            counts[offset as usize] += 1;
        }
    }
    let mut n = 0;
    for (i, count) in counts.into_iter().enumerate() {
        n += count;
        if n as f64 >= threshold {
            let plane = (first + i as f64) * 0.5;
            return Some(if plane - zmin <= cap { plane } else { zmin });
        }
    }
    Some(zmin)
}

#[pyfunction(pass_module)]
pub(super) fn _support_z(api: &Api<'_>, z: &Obj<'_>) -> PyResult<f64> {
    let host = api.getattr("_host")?;
    let zmin = z.call_method0("min")?.extract::<f64>()?;
    let threshold = host.getattr("SUPPORT_SHARE")?.mul(z.len()?)?;
    let step = host.getattr("SUPPORT_BIN_M")?;
    let cap = host.getattr("SUPPORT_DZ_CAP")?.extract::<f64>()?;
    if step.extract::<f64>()? == 0.5 {
        if let Some(value) = support(z, zmin, threshold.extract()?, cap) {
            return Ok(value);
        }
    }
    // Keep dtype-dependent division, casting, rank errors and non-finite
    // behavior on the array path. Bin counts do not depend on input order.
    let np = host.getattr("np")?;
    let bins = np
        .call_method1("floor", (z.div(&step)?,))?
        .call_method1("astype", (np.getattr("int64")?,))?;
    let bins = if bins.getattr("ndim")?.extract::<usize>()? == 1 {
        bins
    } else {
        let kw = PyDict::new(api.py());
        kw.set_item("kind", "stable")?;
        bins.get_item(np.call_method("argsort", (&bins,), Some(&kw))?)?
    };
    let first = bins.call_method0("min")?;
    let counts = np.call_method1("bincount", (bins.sub(&first)?,))?;
    let sums = np.call_method1("cumsum", (&counts,))?;
    let k = np
        .call_method1("searchsorted", (sums, threshold))?
        .extract::<usize>()?;
    if k >= counts.len()? {
        return Ok(zmin);
    }
    let plane = first.add(k)?.mul(step)?.extract::<f64>()?;
    Ok(if plane - zmin <= cap { plane } else { zmin })
}

// Avoid full coordinate copies and temporary ufunc arrays on the usual
// contiguous (n,3) float64 mesh. NumPy handles unusual magnitudes, shapes,
// memory order and non-finite values with its original error policy.
fn rotate<'py>(p: &Obj<'py>, cos: &Obj<'py>, sin: &Obj<'py>) -> Option<Obj<'py>> {
    if !p.is_exact_instance_of::<PyArray2<f64>>()
        || !cos.is_exact_instance_of::<PyFloat>()
        || !sin.is_exact_instance_of::<PyFloat>()
    {
        return None;
    }
    let ordinary = |x: f64| (x == 0.) | ((x.abs() >= 1e-120) & (x.abs() <= 1e120));
    let (c, s) = (cos.extract::<f64>().ok()?, sin.extract::<f64>().ok()?);
    if !ordinary(c) || !ordinary(s) {
        return None;
    }
    let data = p.extract::<PyReadonlyArray2<'_, f64>>().ok()?;
    if data.shape()[1] != 3 || !data.is_c_contiguous() {
        return None;
    }
    let points = data.as_slice().ok()?;
    let result = new_array::<f64>(p.py(), &[data.shape()[0], 3], true).ok()?;
    let mut valid = true;
    {
        let mut dst = result.try_readwrite().ok()?;
        for (input, out) in points
            .chunks_exact(3)
            .zip(dst.as_slice_mut().ok()?.chunks_exact_mut(3))
        {
            let (x, y) = (input[0], input[1]);
            valid &= ordinary(x) & ordinary(y);
            out[0] = x * c - y * s;
            out[1] = x * s + y * c;
            out[2] = input[2];
        }
    }
    valid.then(|| result.into_any())
}

#[pyfunction(pass_module)]
pub(super) fn rotate_xz<'py>(
    api: &Api<'py>,
    positions: &Obj<'py>,
    yaw_deg: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = api.py();
    let host = api.getattr(intern!(py, "_host"))?;
    let np = host.getattr(intern!(py, "np"))?;
    if !yaw_deg.is_truthy()? {
        let dtype = np.getattr(intern!(py, "float64"))?;
        return np.call_method1(intern!(py, "asarray"), (positions, dtype));
    }
    let rad = host.getattr("math")?.call_method1("radians", (yaw_deg,))?;
    let c = host.getattr("dmath")?.call_method1("cos", (&rad,))?;
    let s = host.getattr("dmath")?.call_method1("sin", (rad,))?;
    if let Some(output) = rotate(positions, &c, &s) {
        return Ok(output);
    }
    let kw = PyDict::new(api.py());
    kw.set_item("copy", true)?;
    let p = np.call_method("array", (positions, np.getattr("float64")?), Some(&kw))?;
    let rows = api.py().get_type::<PySlice>().call1((api.py().None(),))?;
    let x = p.get_item((&rows, 0))?.call_method0("copy")?;
    let y = p.get_item((&rows, 1))?.call_method0("copy")?;
    p.set_item((&rows, 0), x.mul(&c)?.sub(y.mul(&s)?)?)?;
    p.set_item((&rows, 1), x.mul(s)?.add(y.mul(c)?)?)?;
    Ok(p)
}
