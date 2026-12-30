//! Identifiers for the existing BeamMP v2 pack and sharing protocol.
//! Use the same JSON, epoch order and formatted item keys as the Lua store.
use crate::dm::Dm;
use pyo3::{
    exceptions::PyZeroDivisionError,
    intern,
    prelude::*,
    types::{PyBytes, PyDict, PyFloat, PyString},
};
use sha1::{Digest, Sha1};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn code_string(py: Python<'_>, bytes: &[u8]) -> PyResult<Py<PyString>> {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut buf = [0u8; 40];
    for (pair, b) in buf.chunks_exact_mut(2).zip(bytes) {
        pair[0] = DIGITS[(b >> 4) as usize];
        pair[1] = DIGITS[(b & 15) as usize];
    }
    Ok(PyString::from_bytes(py, &buf[..bytes.len() * 2])?.unbind())
}

fn json_code(cx: &Ctx<'_>, obj: &Obj<'_>) -> PyResult<Py<PyString>> {
    let py = cx.py();
    // Use the host encoder until arbitrary __str__ and JSON key types retire.
    let json = cx.getattr(intern!(py, "json"))?;
    let kwargs = PyDict::new(py);
    kwargs.set_item(intern!(py, "sort_keys"), true)?;
    kwargs.set_item(intern!(py, "default"), py.get_type::<PyString>())?;
    let text = json.call_method(intern!(py, "dumps"), (obj,), Some(&kwargs))?;
    let digest = if let Ok(s) = text.cast_exact::<PyString>() {
        Sha1::digest(s.to_str()?.as_bytes())
    } else {
        let raw = text.call_method0(intern!(py, "encode"))?;
        Sha1::digest(raw.cast::<PyBytes>()?.as_bytes())
    };
    code_string(py, &digest[..8])
}

#[pyfunction]
pub(super) fn mw_expect_code(cx: &Ctx<'_>, expect: &Obj<'_>) -> PyResult<Py<PyString>> {
    json_code(cx, expect)
}

#[pyfunction]
pub(super) fn mw_share_code(cx: &Ctx<'_>, parts: &Obj<'_>) -> PyResult<Py<PyString>> {
    json_code(cx, parts)
}

#[pyfunction]
pub(super) fn mw_plans_code(cx: &Ctx<'_>, expect: &Obj<'_>) -> PyResult<Py<PyString>> {
    let py = cx.py();
    let revisit = py.import(intern!(py, "revisit"))?;
    let envelope = PyDict::new(py);
    envelope.set_item(intern!(py, "expect"), expect)?;
    envelope.set_item(
        intern!(py, "share_epoch"),
        revisit.getattr(intern!(py, "DEC_EPOCH"))?,
    )?;
    envelope.set_item(
        intern!(py, "iso"),
        revisit.getattr(intern!(py, "ISO_EPOCH"))?,
    )?;
    json_code(cx, envelope.as_any())
}

fn formatted<'py>(obj: &Obj<'py>) -> PyResult<Bound<'py, PyString>> {
    if let Ok(s) = obj.cast_exact::<PyString>() {
        return Ok(s.clone());
    }
    let py = obj.py();
    Ok(py
        .import(intern!(py, "builtins"))?
        .call_method1(intern!(py, "format"), (obj,))?
        .cast_into::<PyString>()?)
}

fn pair_digest(left: &Bound<'_, PyString>, right: &Bound<'_, PyString>) -> PyResult<[u8; 20]> {
    if let (Ok(a), Ok(b)) = (left.to_str(), right.to_str()) {
        // Avoid allocating the combined string and a UTF-8 bytes object per item.
        return Ok(Sha1::new()
            .chain_update(a)
            .chain_update(b"|")
            .chain_update(b)
            .finalize()
            .into());
    }
    // Join before encoding so unpaired surrogates report the original offset.
    let py = left.py();
    let text = intern!(py, "|").call_method1(intern!(py, "join"), ((left, right),))?;
    let raw = text.call_method0(intern!(py, "encode"))?;
    Ok(Sha1::digest(raw.cast::<PyBytes>()?.as_bytes()).into())
}

#[pyfunction]
pub(super) fn mw_item_id(cx: &Ctx<'_>, code: &Obj<'_>, key: &Obj<'_>) -> PyResult<Py<PyString>> {
    let digest = pair_digest(&formatted(code)?, &formatted(key)?)?;
    code_string(cx.py(), &digest)
}

#[pyfunction]
pub(super) fn mw_owner<'py>(
    cx: &Ctx<'py>,
    members: &Obj<'py>,
    key: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let mut best = py.None().into_bound(py);
    if !members.is_truthy()? {
        return Ok(best);
    }
    let mut best_score = f64::NEG_INFINITY;
    let id = intern!(py, "id");
    for m in members.try_iter()? {
        let m = m?;
        let w = m.call_method1(intern!(py, "get"), (intern!(py, "w"),))?;
        let weight = if !w.is_truthy()? {
            1.0
        } else if let Ok(f) = w.cast_exact::<PyFloat>() {
            f.value()
        } else {
            py.get_type::<PyFloat>().call1((w,))?.extract::<f64>()?
        };
        let digest = pair_digest(&formatted(key)?, &formatted(&m.get_item(id)?)?)?;
        let head = u64::from_be_bytes(digest[..8].try_into().unwrap());
        let uniform = (head as f64 + 0.5) / 18_446_744_073_709_551_616.0;
        let denom = uniform.dln();
        if denom == 0.0 {
            return Err(PyZeroDivisionError::new_err("float division by zero"));
        }
        let score = -weight / denom;
        if score > best_score
            || (score == best_score && m.get_item(id)?.str()?.as_any().lt(best.str()?)?)
        {
            best = m.get_item(id)?;
            best_score = score;
        }
    }
    Ok(best)
}
