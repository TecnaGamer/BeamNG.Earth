//! Decisions for the pinned turbine files. The host owns streams,
//! hashing, array loading, cache publication and warnings.
use super::table;
use numpy::{PyArray1, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::PyValueError,
    prelude::*,
    types::{PySlice, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn wt_check_digest(
    actual: &str,
    expected: &Obj<'_>,
    global_index: bool,
) -> PyResult<()> {
    if PyString::new(expected.py(), actual).as_any().ne(expected)? {
        return Err(PyValueError::new_err(if global_index {
            "global turbine index differs from its source fingerprint"
        } else {
            "Phase 1 OSM snapshot differs from its pinned fingerprint"
        }));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn wt_check_selection(count: usize) -> PyResult<()> {
    if count != 1 {
        return Err(PyValueError::new_err(
            "Phase 1 snapshot must contain the selected turbine",
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn wt_mirror_key<'py>(digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    digest.get_item(PySlice::new(digest.py(), 0, 16, 1))
}

/// Only independent writable columns can be reused without copying when
/// the archive closes. Validation freezes all columns together afterwards.
#[pyfunction]
pub(super) fn wt_reusable(
    exact_array: bool,
    ndim: usize,
    contiguous: bool,
    owned: bool,
    writable: bool,
) -> bool {
    exact_array && ndim == 1 && contiguous && owned && writable
}

// Four aligned columns have already been checked for equal, nonzero lengths.
// A single read-only pass avoids the full-length masks and float temporaries.
fn valid(lat: &Obj<'_>, lon: &Obj<'_>, ids: &Obj<'_>, kind: &Obj<'_>) -> Option<bool> {
    macro_rules! column {
        ($x:ident,$t:ty) => {{
            let v = $x.cast_exact::<PyArray1<$t>>().ok()?;
            if !v.is_aligned() || !v.is_c_contiguous() {
                return None;
            }
            v.try_readonly().ok()?
        }};
    }
    let lat = column!(lat, f64);
    let lon = column!(lon, f64);
    let ids = column!(ids, i64);
    let kind = column!(kind, u8);
    let lat = lat.as_slice().ok()?;
    let lon = lon.as_slice().ok()?;
    let ids = ids.as_slice().ok()?;
    let kind = kind.as_slice().ok()?;
    Some(table::valid(lat, lon, ids, kind))
}

#[pyfunction]
pub(super) fn wt_validate<'py>(cx: &Ctx<'py>, arrays: &Obj<'py>) -> PyResult<()> {
    let py = cx.py();
    let lat = arrays.get_item("lat")?;
    let n = lat.len()?;
    let lengths = || PyValueError::new_err("invalid global turbine array lengths");
    if n == 0 {
        return Err(lengths());
    }
    for a in arrays.call_method0("values")?.try_iter()? {
        if a?.getattr("shape")?.ne((n,))? {
            return Err(lengths());
        }
    }
    let ids = arrays.get_item("osm_id")?;
    let is_int =
        |a: &Obj<'py>| PyString::new(py, "iu").contains(a.getattr("dtype")?.getattr("kind")?);
    if !is_int(&ids)? {
        return Err(PyValueError::new_err("non-integer OSM identities"));
    }
    let kind = arrays.get_item("osm_type")?;
    if !is_int(&kind)? {
        return Err(PyValueError::new_err("non-integer OSM identities"));
    }
    let lon = arrays.get_item("lon")?;
    let ok = if let Some(answer) = valid(&lat, &lon, &ids, &kind) {
        answer
    } else {
        // Other numeric types, strides and malformed inputs retain NumPy's
        // exact scalar conversion, error order and integer overflow behavior.
        let np = cx.getattr("np")?;
        let slice = py.import("builtins")?.getattr("slice")?;
        let any = |a: Obj<'py>| a.call_method0("any")?.is_truthy();
        np.call_method1("isfinite", (&lat,))?
            .call_method0("all")?
            .is_truthy()?
            && np
                .call_method1("isfinite", (&lon,))?
                .call_method0("all")?
                .is_truthy()?
            && !any(np
                .call_method1("abs", (&lat,))?
                .rich_compare(85, CompareOp::Gt)?)?
            && !any(np
                .call_method1("abs", (&lon,))?
                .rich_compare(180, CompareOp::Gt)?)?
            && !any(lat
                .get_item(slice.call1((1, py.None()))?)?
                .rich_compare(lat.get_item(slice.call1((-1,))?)?, CompareOp::Lt)?)?
            && !any(ids.rich_compare(0, CompareOp::Le)?)?
            && !any(kind
                .rich_compare(0, CompareOp::Lt)?
                .bitor(kind.rich_compare(1, CompareOp::Gt)?)?)?
    };
    if !ok {
        return Err(PyValueError::new_err(
            "invalid coordinates, order or OSM identities",
        ));
    }
    for a in arrays.call_method0("values")?.try_iter()? {
        a?.getattr("flags")?.setattr("writeable", false)?;
    }
    Ok(())
}
