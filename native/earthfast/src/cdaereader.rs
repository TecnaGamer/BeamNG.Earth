//! Parse the shape tables once. Patch operations keep borrowed byte ranges,
//! allocating a writable file only when a callback changes vertex data.
pub(super) mod core;
use self::core::{Reader, Value};
use crate::cdaez;
use numpy::{ndarray::Array2, IntoPyArray};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyDict, PyList, PyTuple},
    IntoPyObjectExt,
};
use std::{borrow::Cow, ops::Range};
pyo3::create_exception!(earthfast, CdaeReadError, PyValueError);
type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
fn read<T>(v: Result<T, String>) -> PyResult<T> {
    v.map_err(CdaeReadError::new_err)
}

fn object<'py>(py: Python<'py>, v: Value<'_>) -> PyResult<Obj<'py>> {
    match v {
        Value::Nil => Ok(py.None().into_bound(py)),
        Value::Int(x) => x.into_bound_py_any(py),
        Value::Bool(x) => x.into_bound_py_any(py),
        Value::Float(x) => x.into_bound_py_any(py),
        Value::Text(b) => String::from_utf8_lossy(b).as_ref().into_bound_py_any(py),
        Value::Bytes(b) => Ok(PyBytes::new(py, b).into_any()),
        Value::Array(a) => {
            let items = PyList::empty(py);
            for v in a {
                items.append(object(py, v)?)?;
            }
            Ok(items.into_any())
        }
        Value::Map(a) => {
            let items = PyDict::new(py);
            for (k, v) in a {
                items.set_item(object(py, k)?, object(py, v)?)?;
            }
            Ok(items.into_any())
        }
    }
}

#[pyfunction]
fn cdae_read_one<'py>(py: Python<'py>, data: &[u8], at: usize) -> PyResult<(Obj<'py>, usize)> {
    let mut r = Reader { data, at };
    Ok((object(py, read(r.next())?)?, r.at))
}

fn header<'py>(py: Python<'py>, data: &[u8]) -> PyResult<(Dict<'py>, usize)> {
    if data.len() < 8 {
        return Err(CdaeReadError::new_err("file too short"));
    }
    let size = u32::from_le_bytes(data[4..8].try_into().unwrap()) as usize;
    let (v, end) = cdae_read_one(py, data, 8)?;
    if size != end - 8 {
        return Err(CdaeReadError::new_err("bad header"));
    }
    Ok((
        v.cast_into::<PyDict>()
            .map_err(|_| CdaeReadError::new_err("bad header"))?,
        end,
    ))
}

fn vectors(r: &mut Reader<'_>, out: &Dict<'_>, keys: &Bound<'_, PyTuple>) -> PyResult<()> {
    for key in keys.iter() {
        let (n, w, b) = read(r.vector())?;
        out.set_item(key, (n, w, PyBytes::new(out.py(), b)))?;
    }
    Ok(())
}

#[pyfunction]
fn cdae_decode<'py>(
    py: Python<'py>,
    data: &[u8],
    shape_keys: &Bound<'py, PyTuple>,
    mesh_keys: &Bound<'py, PyTuple>,
) -> PyResult<Dict<'py>> {
    if data.len() < 8 {
        return Err(CdaeReadError::new_err("file too short"));
    }
    let version = u32::from_le_bytes(data[..4].try_into().unwrap());
    if version & 255 != 31 {
        return Err(CdaeReadError::new_err(format!(
            "unsupported shape version word 0x{version:08x}"
        )));
    }
    let (mut h, mut at) = header(py, data)?;
    let mut bytes = Cow::Borrowed(data);
    if let Some(c) = h.get_item("compression")? {
        if c.is_truthy()? {
            bytes = py
                .detach(|| cdaez::plain(data))
                .map_err(|e| CdaeReadError::new_err(format!("compressed body: {e}")))?;
            (h, at) = header(py, &bytes)?;
        }
    }
    let length = bytes.len() - at;
    let stated = h
        .get_item("bodysize")?
        .unwrap_or_else(|| py.None().into_bound(py));
    if !stated.eq(length)? {
        return Err(CdaeReadError::new_err(format!(
            "body size {length} != header bodysize {stated}"
        )));
    }
    let mut r = Reader { data: &bytes, at };
    let out = PyDict::new(py);
    out.set_item("version", version)?;
    out.set_item("header", h)?;
    out.set_item("smallestVisibleSize", read(r.float())?)?;
    out.set_item("smallestVisibleDL", read(r.int())?)?;
    out.set_item("radius", read(r.float())?)?;
    out.set_item("tubeRadius", read(r.float())?)?;
    out.set_item("center", read(r.floats::<3>())?.to_vec())?;
    out.set_item("bounds", read(r.floats::<6>())?.to_vec())?;
    vectors(&mut r, &out, shape_keys)?;
    let names = PyList::empty(py);
    for _ in 0..read(r.int())? {
        names.append(object(py, read(r.next())?)?)?;
    }
    out.set_item("names", names)?;
    let meshes = PyList::empty(py);
    for _ in 0..read(r.int())? {
        let m = PyDict::new(py);
        let kind = read(r.int())?;
        m.set_item("type", kind)?;
        if kind == 0 {
            for key in ["numFrames", "numMatFrames", "parentMesh"] {
                m.set_item(key, read(r.int())?)?;
            }
            m.set_item("bounds", read(r.floats::<6>())?.to_vec())?;
            m.set_item("center", read(r.floats::<3>())?.to_vec())?;
            m.set_item("radius", read(r.float())?)?;
            vectors(&mut r, &m, mesh_keys)?;
            m.set_item("vertsPerFrame", read(r.int())?)?;
            m.set_item("flags", read(r.int())?)?;
        } else if kind != 4 {
            return Err(CdaeReadError::new_err(format!(
                "mesh type {kind} not supported"
            )));
        }
        meshes.append(m)?;
    }
    out.set_item("meshes", meshes)?;
    if read(r.int())? != 0 {
        return Err(CdaeReadError::new_err("sequences are not supported"));
    }
    out.set_item("numSequences", 0)?;
    let materials = PyList::empty(py);
    for _ in 0..read(r.int())? {
        let m = PyDict::new(py);
        m.set_item("name", object(py, read(r.next())?)?)?;
        for key in ["flags", "reflectanceMap", "bumpMap", "detailMap"] {
            m.set_item(key, read(r.int())?)?;
        }
        m.set_item("detailScale", read(r.float())?)?;
        m.set_item("reflectionAmount", read(r.float())?)?;
        materials.append(m)?;
    }
    out.set_item("materials", materials)?;
    if r.at != bytes.len() {
        return Err(CdaeReadError::new_err(format!(
            "{} trailing bytes",
            bytes.len() - r.at
        )));
    }
    Ok(out)
}

// Record offsets while borrowing the original vectors. The caller can keep
// the compressed input unchanged if no callback returns different bytes.
fn positions(
    data: &[u8],
    shape_count: usize,
    mesh_count: usize,
) -> Result<Vec<(i64, Range<usize>)>, String> {
    let mut r = Reader { data, at: 8 };
    r.next()?;
    r.float()?;
    r.int()?;
    r.float()?;
    r.float()?;
    r.floats::<3>()?;
    r.floats::<6>()?;
    for _ in 0..shape_count {
        r.vector()?;
    }
    for _ in 0..r.int()? {
        r.next()?;
    }
    let mut ranges = Vec::new();
    for k in 0..r.int()? {
        let kind = r.int()?;
        if kind == 4 {
            continue;
        }
        if kind != 0 {
            return Err(format!("mesh type {kind} not supported"));
        }
        r.int()?;
        r.int()?;
        r.int()?;
        r.floats::<6>()?;
        r.floats::<3>()?;
        r.float()?;
        for j in 0..mesh_count {
            let (n, size, b) = r.vector()?;
            if j == 0 && n > 0 {
                if size != 12 {
                    return Err("expected three float32 coordinates per vertex".into());
                }
                ranges.push((k, r.at - b.len()..r.at));
            }
        }
        r.int()?;
        r.int()?;
    }
    Ok(ranges)
}

#[pyfunction]
fn cdae_patch<'py>(
    py: Python<'py>,
    data: &[u8],
    callback: &Obj<'py>,
    shape_count: usize,
    mesh_count: usize,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let (mut bytes, ranges) = read(py.detach(|| -> Result<_, String> {
        // Validate nesting and lengths before the compression header walker.
        Reader { data, at: 8 }.next()?;
        let b = cdaez::plain(data)?;
        let ranges = positions(&b, shape_count, mesh_count)?;
        Ok((b, ranges))
    }))?;
    let packed = matches!(bytes, Cow::Owned(_));
    let mut changed = false;
    let np = py.import("numpy")?;
    for (k, span) in ranges {
        let n = span.len() / 12;
        let points = bytes[span.clone()]
            .chunks_exact(4)
            .map(|part| f32::from_le_bytes(part.try_into().unwrap()))
            .collect();
        let verts = Array2::from_shape_vec((n, 3), points)
            .unwrap()
            .into_pyarray(py);
        let updated = callback.call1((k, verts))?;
        if updated.is_none() {
            continue;
        }
        let values = np
            .call_method1("asarray", (updated, "<f4"))?
            .call_method1("reshape", (n, 3))?;
        let raw = values.call_method0("tobytes")?;
        let got = raw.cast::<PyBytes>()?.as_bytes();
        if got != &bytes[span.clone()] {
            if got.len() != span.len() {
                return Err(CdaeReadError::new_err("vertex count changed"));
            }
            bytes.to_mut()[span].copy_from_slice(got);
            changed = true;
        }
    }
    if !changed {
        return Ok(None);
    }
    if packed {
        let out = read(py.detach(|| cdaez::packed(&bytes, cdaez::LEVEL)))?;
        return Ok(Some(PyBytes::new(py, &out)));
    }
    Ok(Some(PyBytes::new(py, &bytes)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CDAE_READER_ABI", 1)?;
    m.add("CdaeReadError", m.py().get_type::<CdaeReadError>())?;
    m.add_function(wrap_pyfunction!(cdae_read_one, m)?)?;
    m.add_function(wrap_pyfunction!(cdae_decode, m)?)?;
    m.add_function(wrap_pyfunction!(cdae_patch, m)?)
}
