//! Archive decisions over in-memory records. The host owns all streams,
//! JSON encoding, file publication and error handling.
use super::index;
use pyo3::{
    exceptions::PyValueError,
    intern,
    prelude::*,
    types::{PyBytes, PyDict, PyList, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub(super) fn bp_prefix<'py>(py: Python<'py>, magic: &[u8], size: u64) -> Bound<'py, PyBytes> {
    PyBytes::new(py, &index::prefix(magic, size))
}

#[pyfunction]
pub(super) fn bp_payload_start(magic_len: usize, size: u64) -> u128 {
    index::payload_start(magic_len, size)
}

#[pyfunction]
pub(super) fn bp_check_magic(got: &[u8], expected: &[u8], path: &Obj<'_>) -> PyResult<()> {
    if got != expected {
        let name = path.call_method1("__format__", ("",))?;
        return Err(PyValueError::new_err(
            name.add(": not a bake pack")?.unbind(),
        ));
    }
    Ok(())
}

/// Publish an item's position only after its write returned successfully.
#[pyfunction]
pub(super) fn bp_record_item<'py>(
    items: &Bound<'py, PyDict>,
    key: &Obj<'py>,
    offset: &Obj<'py>,
    length: usize,
) -> PyResult<Obj<'py>> {
    let pos = PyList::empty(items.py());
    pos.append(offset)?;
    pos.append(length)?;
    items.set_item(key, pos)?;
    offset.add(length)
}

#[pyfunction]
pub(super) fn bp_fields<'py>(doc: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = doc.py();
    let field = |key: &str| -> PyResult<_> {
        let value = doc.call_method1(intern!(py, "get"), (key,))?;
        Ok(if value.is_truthy()? {
            value
        } else {
            PyDict::new(py).into_any()
        })
    };
    Ok((field("meta")?, field("items")?))
}

// Use the host's integer operators for malformed offsets too. A bad length
// must not be consulted until after the seek succeeded.
#[pyfunction]
pub(super) fn bp_position<'py>(base: &Obj<'py>, pos: &Obj<'py>) -> PyResult<Obj<'py>> {
    base.add(pos.get_item(0)?)
}

#[pyfunction]
pub(super) fn bp_complete(actual: usize, pos: &Obj<'_>) -> PyResult<bool> {
    actual
        .into_pyobject(pos.py())?
        .as_any()
        .eq(pos.get_item(1)?)
}

#[pyfunction]
pub(super) fn bp_index_document(value: &Obj<'_>) -> bool {
    value.is_instance_of::<PyDict>()
}

#[pyfunction]
pub(super) fn bp_index_row<'py>(
    name: &Obj<'py>,
    size: &Obj<'py>,
    meta: &Obj<'py>,
    items: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = name.py();
    let row = PyDict::new(py);
    row.set_item("name", name)?;
    row.set_item("size", size)?;
    row.set_item("bbox", meta.call_method1("get", ("bbox",))?)?;
    let fields = PyDict::new(py);
    for pair in meta.call_method0("items")?.try_iter()? {
        let pair = pair?;
        let k = pair.get_item(0)?;
        let publish = match k
            .cast_exact::<PyString>()
            .ok()
            .and_then(|s| s.to_str().ok())
        {
            Some(text) => index::is_public_field(text),
            None => !k.eq("bbox")? && !k.eq("made")?,
        };
        if publish {
            fields.set_item(k, pair.get_item(1)?)?;
        }
    }
    row.set_item("meta", fields)?;
    row.set_item("items", items.len()?)?;
    Ok(row)
}
