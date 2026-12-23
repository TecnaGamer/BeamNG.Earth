use super::pack::Pack;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PySlice, PyString};

fn int(v: &Bound<'_, PyAny>) -> Option<i64> {
    v.cast_exact::<PyInt>().ok()?.extract().ok()
}
fn grid(k: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
    Ok(1i32.into_pyobject(k.py())?.as_any().lshift(k)?.unbind())
}

#[pyfunction]
pub(super) fn tp_pack_of<'py>(
    cx: &Bound<'py, PyModule>,
    z: &Bound<'py, PyAny>,
    x: &Bound<'py, PyAny>,
    y: &Bound<'py, PyAny>,
    k: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.py();
    if let (Some(x), Some(y), Some(k @ 0..=31)) = (int(x), int(y), int(k)) {
        let n = 1_i64 << k;
        return Ok(((z, x >> k, y >> k), (y & (n - 1)) * n + (x & (n - 1)))
            .into_pyobject(py)?
            .into_any());
    }
    let n = grid(k)?.into_bound(py);
    let cell = (z, x.rshift(k)?, y.rshift(k)?);
    let index = y.bitand(n.sub(1)?)?.mul(&n)?.add(x.bitand(n.sub(1)?)?)?;
    Ok((cell, index).into_pyobject(py)?.into_any())
}
#[pyfunction]
pub(super) fn tp_tile_at<'py>(
    cx: &Bound<'py, PyModule>,
    z: &Bound<'py, PyAny>,
    px: &Bound<'py, PyAny>,
    py: &Bound<'py, PyAny>,
    k: &Bound<'py, PyAny>,
    i: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let gil = cx.py();
    if let (Some(x), Some(y), Some(k @ 0..=31), Some(i)) = (int(px), int(py), int(k), int(i)) {
        let n = 1_i64 << k;
        if let (Some(tx), Some(ty)) = (
            x.checked_mul(n)
                .and_then(|v| v.checked_add(i.rem_euclid(n))),
            y.checked_mul(n)
                .and_then(|v| v.checked_add(i.div_euclid(n))),
        ) {
            return Ok((z, tx, ty).into_pyobject(gil)?.into_any());
        }
    }
    let n = grid(k)?.into_bound(gil);
    Ok((
        z,
        px.lshift(k)?.add(i.rem(&n)?)?,
        py.lshift(k)?.add(i.floor_div(&n)?)?,
    )
        .into_pyobject(gil)?
        .into_any())
}
#[pyfunction]
pub(super) fn tp_path<'py>(
    cx: &Bound<'py, PyModule>,
    z: &Bound<'py, PyAny>,
    px: &Bound<'py, PyAny>,
    py: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    PyString::new(cx.py(), "{}/{}/{}.bngp").call_method1("format", (z, px, py))
}

fn error(cx: &Bound<'_, PyModule>, msg: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(cx.getattr("PackError")?.call1((msg,))?))
}

#[pyfunction]
pub(super) fn tp_parse<'py>(
    cx: &Bound<'py, PyModule>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.py();
    let tiles = PyDict::new(py);
    if let Ok(b) = data.cast_exact::<PyBytes>() {
        let pack = match Pack::read(b.as_bytes()) {
            Ok(v) => v,
            Err(e) => return Err(error(cx, e)?),
        };
        for t in pack.tiles() {
            let (i, part) = match t {
                Ok(v) => v,
                Err(e) => return Err(error(cx, e)?),
            };
            tiles.set_item(i, PyBytes::new(py, part))?;
        }
        return Ok((pack.z, pack.x, pack.y, pack.k, tiles)
            .into_pyobject(py)?
            .into_any());
    }
    // Keep each buffer read and slice visible to bytearray, memoryview and subclasses.
    if data.len()? < 16 {
        return Err(error(cx, "short pack")?);
    }
    let head = cx.getattr("HEAD")?.call_method1("unpack_from", (data, 0))?;
    let k = head.get_item(2)?.extract::<u8>()?;
    if !head.get_item(0)?.eq(cx.getattr("MAGIC")?)? || !head.get_item(1)?.eq(1)? || k > 6 {
        return Err(error(cx, "not a pack")?);
    }
    let count = 1usize << (2 * k);
    let base = 16 + 8 * count;
    if data.len()? < base {
        return Err(error(cx, "short pack table")?);
    }
    let unpack = cx.getattr("struct")?.getattr("unpack_from")?;
    for i in 0..count {
        let (off, size) = unpack
            .call1(("<II", data, 16 + 8 * i))?
            .extract::<(usize, usize)>()?;
        if size > 0 {
            let start = base + off;
            if start + size > data.len()? {
                return Err(error(cx, "tile past the pack's end")?);
            }
            tiles.set_item(
                i,
                data.get_item(py.get_type::<PySlice>().call1((start, start + size))?)?,
            )?;
        }
    }
    Ok((
        head.get_item(3)?,
        head.get_item(5)?,
        head.get_item(6)?,
        k,
        tiles,
    )
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
pub(super) fn tp_build<'py>(
    cx: &Bound<'py, PyModule>,
    z: &Bound<'py, PyAny>,
    px: &Bound<'py, PyAny>,
    py: &Bound<'py, PyAny>,
    k: &Bound<'py, PyAny>,
    tiles: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let gil = cx.py();
    // The packer supplies a plain dict of integer indices and immutable tile bytes.
    // Join header, table and tiles once so a second body-sized allocation is unnecessary.
    if let (Ok(dict), Some(k @ 0..=6), Some(z @ 0..=255), Some(x), Some(y)) = (
        tiles.cast_exact::<PyDict>(),
        int(k),
        int(z),
        int(px),
        int(py),
    ) {
        if let (Ok(x), Ok(y)) = (u32::try_from(x), u32::try_from(y)) {
            if dict.iter().all(|(i, b)| {
                i.is_exact_instance_of::<PyInt>() && b.is_exact_instance_of::<PyBytes>()
            }) {
                let count = 1usize << (2 * k);
                let mut prefix = Vec::with_capacity(16 + 8 * count);
                prefix.extend(b"BNGP");
                prefix.extend([1, k as u8, z as u8, 0]);
                prefix.extend(x.to_le_bytes());
                prefix.extend(y.to_le_bytes());
                let parts = PyList::empty(gil);
                let mut off = 0u64;
                for i in 0..count {
                    let size = match dict.get_item(i)? {
                        None => 0,
                        Some(bytes) => {
                            let size = bytes.len()?;
                            parts.append(bytes)?;
                            size
                        }
                    };
                    if off > u32::MAX as u64 || size > u32::MAX as usize {
                        cx.getattr("struct")?
                            .call_method1("pack", ("<II", off, size))?;
                    }
                    prefix.extend((off as u32).to_le_bytes());
                    prefix.extend((size as u32).to_le_bytes());
                    off += size as u64;
                }
                parts.insert(0, PyBytes::new(gil, &prefix))?;
                return PyBytes::new(gil, b"").call_method1("join", (parts,));
            }
        }
    }
    let n = grid(k)?.into_bound(gil);
    let count = n.mul(&n)?;
    let mut index = Vec::new();
    let body = PyList::empty(gil);
    let mut offset = 0u128;
    let empty = PyBytes::new(gil, b"");
    for i in PyModule::import(gil, "builtins")?
        .getattr("range")?
        .call1((count,))?
        .try_iter()?
    {
        let b = tiles.call_method1("get", (i?,))?;
        let b = if b.is_truthy()? { &b } else { empty.as_any() };
        index.push((offset, b.len()?));
        body.append(b)?;
        offset += b.len()? as u128;
    }
    let header = cx
        .getattr("HEAD")?
        .call_method1("pack", (cx.getattr("MAGIC")?, 1, k, z, 0, px, py))?;
    let mut table = Vec::with_capacity(8 * index.len());
    for (off, len) in index {
        if off > u32::MAX as u128 || len > u32::MAX as usize {
            cx.getattr("struct")?
                .call_method1("pack", ("<II", off, len))?;
        }
        table.extend((off as u32).to_le_bytes());
        table.extend((len as u32).to_le_bytes());
    }
    let prefix = header.add(PyBytes::new(gil, &table))?;
    prefix.add(empty.call_method1("join", (body,))?)
}
