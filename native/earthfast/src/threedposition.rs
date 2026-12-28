//! Position lookup shared by imported buildings and offline attribution.
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyInt, PyString, PyTuple},
};
mod desc;
mod fix;
mod place;
type Obj<'py> = Bound<'py, PyAny>;

// threedmr._position_stock's order.
const OVERRIDE: usize = 0;
const FIXES: usize = 1;
const FIX: usize = 2;
const DESC: usize = 3;
const DISTANCE: usize = 4;
const POLYGON: usize = 5;
const MODEL: usize = 6;
const BOX: usize = 7;

/// threedmr's own wrappers, whatever its names hold now.
fn stock<'py>(host: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyTuple>> {
    Ok(host
        .get_item(intern!(host.py(), "_position_stock"))?
        .cast_into()?)
}

/// What threedmr's name holds if it is no longer its own wrapper. None: the caller runs the kernel behind the wrapper
/// itself, without the way through Python.
fn replaced<'py>(
    host: &Bound<'py, PyAny>,
    stock: &Bound<'py, PyTuple>,
    name: &Bound<'py, PyString>,
    own: usize,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let now = host.get_item(name)?;
    let same = now.is(&*stock.get_borrowed_item(own)?);
    Ok((!same).then_some(now))
}

/// table.get(key)
fn entry<'py>(table: &Bound<'py, PyAny>, key: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = key.py();
    if let Ok(table) = table.cast_exact::<PyDict>() {
        // (an int always hashes; other keys keep dict.get's own errors)
        if key.is_exact_instance_of::<PyInt>() {
            return Ok(table
                .get_item(key)?
                .unwrap_or_else(|| py.None().into_bound(py)));
        }
    }
    table.call_method1(intern!(py, "get"), (key,))
}

/// The type's name as iter() gives it (numpy.float64), if iter() refuses v and no class of v has an __iter__: CPython
/// has its own messages for such a value.
pub(crate) fn no_iter(v: &Obj<'_>) -> PyResult<Option<String>> {
    for class in v.get_type().mro().iter() {
        if class.getattr("__dict__")?.contains("__iter__")? {
            return Ok(None);
        }
    }
    let Err(e) = v.try_iter() else {
        return Ok(None);
    };
    let text = e.value(v.py()).str()?.to_string();
    Ok(text
        .strip_prefix('\'')
        .and_then(|t| t.strip_suffix("' object is not iterable"))
        .map(str::to_owned))
}

/// a, b = v
pub(crate) fn unpack<'py, const N: usize>(v: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    if let Ok(items) = v.cast_exact::<PyTuple>() {
        if items.len() == N {
            let mut out = std::array::from_fn(|_| v.clone());
            for (slot, item) in out.iter_mut().zip(items.iter()) {
                *slot = item;
            }
            return Ok(out);
        }
    }
    let mut it = match v.try_iter() {
        Ok(it) => it,
        Err(e) => {
            return Err(match no_iter(v)? {
                Some(kind) => {
                    PyTypeError::new_err(format!("cannot unpack non-iterable {kind} object"))
                }
                None => e,
            })
        }
    };
    let mut result = std::array::from_fn(|_| v.clone());
    for (i, slot) in result.iter_mut().enumerate() {
        *slot = it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {i})"
            ))
        })?;
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(result)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    fix::register(m)?;
    desc::register(m)?;
    place::register(m)?;
    m.add("THREED_POSITION_ABI", 1)
}
