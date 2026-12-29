//! Decide which model edge direction to align to the mapped footprint.
use numpy::{PyArray1, PyReadonlyArray1};
use pyo3::{
    prelude::*,
    types::{PyDict, PyFloat, PySlice},
};

type Obj<'py> = Bound<'py, PyAny>;

// Return None for inputs needing general NumPy ordering or numeric dispatch.
fn dominant(centers: &[f64], weights: &[f64], near: Option<f64>) -> Option<f64> {
    if centers.len() != weights.len() {
        return None;
    }
    // A stable ascending sort read backwards prefers the *last* equal bin.
    // Keep just its two winners as we scan the histogram once.
    let (mut first, mut second) = (0, 0);
    let (mut high, mut next) = (0., 0.);
    for (i, &w) in weights.iter().enumerate() {
        if !w.is_finite() || w < 0. {
            return None;
        }
        if w >= high {
            (second, next) = (first, high);
            (first, high) = (i, w);
        } else if w >= next {
            (second, next) = (i, w);
        }
    }
    // Also defer an empty histogram or a subnormal half-weight comparison.
    if high < 2. * f64::MIN_POSITIVE {
        return None;
    }
    let top = centers[first];
    let Some(near) = near else {
        return Some(top);
    };
    if next < 0.5 * high {
        return Some(top);
    }
    let other = centers[second];
    let distance = |a: f64| {
        let d = (a - near).abs() % 90.;
        d.min(90. - d)
    };
    Some(if distance(top) <= distance(other) {
        top
    } else {
        other
    })
}

#[pyfunction(pass_module, signature = (centers, weights, near=None))]
pub(super) fn _dominant_angle<'py>(
    api: &Bound<'py, PyModule>,
    centers: &Obj<'py>,
    weights: &Obj<'py>,
    near: Option<&Obj<'py>>,
) -> PyResult<Option<f64>> {
    if centers.is_exact_instance_of::<PyArray1<f64>>()
        && weights.is_exact_instance_of::<PyArray1<f64>>()
        && near.is_none_or(|v| v.is_exact_instance_of::<PyFloat>())
    {
        if let (Ok(c), Ok(w)) = (
            centers.extract::<PyReadonlyArray1<'_, f64>>(),
            weights.extract::<PyReadonlyArray1<'_, f64>>(),
        ) {
            if let (Ok(c), Ok(w)) = (c.as_slice(), w.as_slice()) {
                if let Some(a) = dominant(c, w, near.map(|v| v.extract()).transpose()?) {
                    return Ok(Some(a));
                }
            }
        }
    }
    // Respect array subclasses, custom indexing and reflected arithmetic.
    if !weights.call_method0("any")?.is_truthy()? {
        return Ok(None);
    }
    let py = api.py();
    let np = api.getattr("_host")?.getattr("np")?;
    let kw = PyDict::new(py);
    kw.set_item("kind", "stable")?;
    let sorted = np.call_method("argsort", (weights,), Some(&kw))?;
    let order = sorted.get_item(py.get_type::<PySlice>().call1((py.None(), py.None(), -1))?)?;
    let center = |i: i32| {
        py.get_type::<PyFloat>()
            .call1((centers.get_item(order.get_item(i)?)?,))
    };
    let top = center(0)?;
    let Some(near) = near else {
        return top.extract().map(Some);
    };
    if order.len()? < 2
        || weights
            .get_item(order.get_item(1)?)?
            .lt(PyFloat::new(py, 0.5).mul(weights.get_item(order.get_item(0)?)?)?)?
    {
        return top.extract().map(Some);
    }
    let other = center(1)?;
    let distance = |a: &Obj<'py>| -> PyResult<Obj<'py>> {
        let d = a.sub(near)?.abs()?.rem(90.)?;
        let complement = PyFloat::new(py, 90.).sub(&d)?;
        Ok(if complement.lt(&d)? { complement } else { d })
    };
    let chosen = if distance(&top)?.le(distance(&other)?)? {
        top
    } else {
        other
    };
    chosen.extract().map(Some)
}

#[pyfunction(pass_module)]
pub(super) fn _yaw_from_angles<'py>(
    _api: &Bound<'py, PyModule>,
    a_osm: &Obj<'py>,
    a_model: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if a_osm.is_exact_instance_of::<PyFloat>() && a_model.is_exact_instance_of::<PyFloat>() {
        // An exact 45-degree tie maps to -45. Match Python's positive-divisor
        // modulo, including remainders that round back up to 90.
        let delta = a_osm.extract::<f64>()? - a_model.extract::<f64>()?;
        let yaw = (delta + 45.).rem_euclid(90.) - 45.;
        return Ok(PyFloat::new(a_osm.py(), yaw).into_any());
    }
    a_osm.sub(a_model)?.add(45.)?.rem(90.)?.sub(45.)
}
