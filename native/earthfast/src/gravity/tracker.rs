//! Per-pose gravity refresh. Preserve the provider callback's order and
//! short-circuit before inspecting potentially unavailable coordinates.
use pyo3::{basic::CompareOp, exceptions::PyValueError, prelude::*};

#[pyfunction]
pub fn gravity_distance(
    lat1: &Bound<'_, PyAny>,
    lon1: &Bound<'_, PyAny>,
    lat2: &Bound<'_, PyAny>,
    lon2: &Bound<'_, PyAny>,
) -> PyResult<f64> {
    let a = lat1.extract::<f64>()?;
    let b = lat2.extract::<f64>()?;
    let dl = lon2.sub(lon1)?.extract::<f64>()?;
    earth_world::geodesy::checked_distance(a, b, dl)
        .ok_or_else(|| PyValueError::new_err("math domain error"))
}

#[pyfunction]
pub fn gravity_due<'py>(
    tracker: &Bound<'py, PyAny>,
    provider: &Bound<'py, PyAny>,
    lat: &Bound<'py, PyAny>,
    lon: &Bound<'py, PyAny>,
    h: &Bound<'py, PyAny>,
    dh: &Bound<'py, PyAny>,
    ds: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = tracker.py();
    if tracker.getattr("inflight")?.is_truthy()? {
        return Ok(false.into_pyobject(py)?.to_owned().into_any());
    }
    let last = tracker.getattr("last")?;
    if last.is_none() {
        return Ok(true.into_pyobject(py)?.to_owned().into_any());
    }
    let mut it = last.try_iter()?;
    let mut part = |got| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected 4, got {got})"
            ))
        })
    };
    let (llat, llon, lh, src) = (part(0)?, part(1)?, part(2)?, part(3)?);
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 4)",
        ));
    }
    let changed = src.rich_compare(provider.call_method0("source")?, CompareOp::Ne)?;
    if changed.is_truthy()? {
        return Ok(changed);
    }
    // Keep NumPy scalars in their original dtype through the comparison.
    let moved = h.sub(&lh)?.abs()?.rich_compare(dh, CompareOp::Gt)?;
    if moved.is_truthy()? {
        return Ok(moved);
    }
    gravity_distance(&llat, &llon, lat, lon)?
        .into_pyobject(py)?
        .rich_compare(ds, CompareOp::Gt)
}
