//! Disk-only place details for add-ons.
mod info;
mod lookup;
mod mvt;
use pyo3::{exceptions::*, prelude::*, types::*, IntoPyObjectExt};
type Obj<'py> = Bound<'py, PyAny>;
fn invalid(msg: &str) -> PyErr {
    PyValueError::new_err(msg.to_owned())
}

fn as_bytes<'py>(value: &Obj<'py>) -> PyResult<Bound<'py, PyBytes>> {
    if let Ok(b) = value.cast::<PyBytes>() {
        return Ok(b.clone());
    }
    // Reject scalars before bytes(n) can allocate based on an integer.
    value.len()?;
    value
        .py()
        .get_type::<PyBytes>()
        .call1((value,))?
        .cast_into::<PyBytes>()
        .map_err(Into::into)
}
#[pyfunction]
fn pd_varint(b: &Obj<'_>, i: isize) -> PyResult<(u128, isize)> {
    let raw = as_bytes(b)?;
    let data = raw.as_bytes();
    if i < 0 {
        // Negative offsets use Python indexing, including crossing index zero.
        let mut tmp = [0; 10];
        let mut end = i;
        for byte in &mut tmp {
            if end >= data.len() as isize {
                return Err(invalid("truncated varint"));
            }
            *byte = b.get_item(end)?.extract()?;
            end += 1;
            if *byte < 128 {
                break;
            }
        }
        return Ok((mvt::varint(&tmp, &mut 0).map_err(invalid)?, end));
    }
    let mut pos = i as usize;
    let n = mvt::varint(data, &mut pos).map_err(invalid)?;
    Ok((n, pos as isize))
}
#[pyclass(module = "earthfast")]
struct Fields {
    buf: Py<PyAny>,
    end: usize,
    pos: usize,
}
#[pymethods]
impl Fields {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }
    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<(u128, u8, Obj<'py>)>> {
        let raw = self.buf.bind(py);
        if self.pos >= self.end {
            return Ok(None);
        }
        let bytes = as_bytes(raw)?;
        let data = bytes.as_bytes();
        let (f, t, v) = mvt::field(data, &mut self.pos).map_err(invalid)?;
        Ok(Some((
            f,
            t,
            match v {
                mvt::Item::Num(n) => n.into_bound_py_any(py)?,
                mvt::Item::Bytes(b) => {
                    let end = self.pos.min(data.len());
                    raw.get_item(PySlice::new(
                        py,
                        (end - b.len()) as isize,
                        self.pos as isize,
                        1,
                    ))?
                }
            },
        )))
    }
}
#[pyfunction]
fn pd_fields(b: &Obj<'_>) -> PyResult<Fields> {
    Ok(Fields {
        buf: b.clone().unbind(),
        end: b.len()?,
        pos: 0,
    })
}
fn to_py<'py>(py: Python<'py>, v: mvt::Value<'_>) -> PyResult<Obj<'py>> {
    use mvt::Value::*;
    match v {
        Text(s) => Ok(PyString::new(py, &s).into_any()),
        Int(n) => n.into_bound_py_any(py),
        Real(x) => x.into_bound_py_any(py),
        Bool(v) => v.into_bound_py_any(py),
        Empty => Ok(py.None().into_bound(py)),
    }
}
#[pyfunction]
fn pd_value<'py>(b: &Obj<'py>) -> PyResult<Obj<'py>> {
    to_py(
        b.py(),
        mvt::value(as_bytes(b)?.as_bytes()).map_err(invalid)?,
    )
}
#[pyfunction]
fn pd_decode_tile<'py>(
    raw: &Obj<'py>,
    layer: &Obj<'py>,
    gzip: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = raw.py();
    let out = PyDict::new(py);
    if !raw.is_truthy()? {
        return Ok(out);
    }
    // A bad archive callback can return a non-byte object. Preserve the
    // slice and first wire operation before attempting any conversion.
    let zipped = if let Ok(b) = raw.cast_exact::<PyBytes>() {
        b.as_bytes().starts_with(&[31, 139])
    } else {
        raw.get_item(py.get_type::<PySlice>().call1((2,))?)?
            .eq(PyBytes::new(py, &[31, 139]))?
    };
    let bytes = if zipped {
        gzip.call_method1("decompress", (raw,))?
            .cast_into::<PyBytes>()?
    } else {
        if !raw.is_instance_of::<PyBytes>() && raw.len()? > 0 {
            raw.get_item(0)?.bitand(127)?;
        }
        as_bytes(raw)?
    };
    let mut pairs = Vec::new();
    for entry in mvt::layers(bytes.as_bytes()) {
        let l = entry.map_err(invalid)?;
        let name = match l.name {
            Some(name) => PyString::new(py, &name).into_any(),
            None => py.None().into_bound(py),
        };
        if name.ne(layer)? {
            continue;
        }
        let keys: Vec<_> = l.keys.iter().map(|k| PyString::new(py, k)).collect();
        let vals: Vec<_> = l
            .values
            .into_iter()
            .map(|v| to_py(py, v))
            .collect::<PyResult<_>>()?;
        for feature in l.features {
            mvt::tags(feature, keys.len(), vals.len(), &mut pairs).map_err(invalid)?;
            let tags = PyDict::new(py);
            for &(ki, vi) in &pairs {
                tags.set_item(&keys[ki], &vals[vi])?
            }
            if let Some(id) = tags.get_item(pyo3::intern!(py, "id"))? {
                if id.is_instance_of::<PyString>() && id.is_truthy()? {
                    out.set_item(id, tags)?
                }
            }
        }
    }
    Ok(out)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PLACE_DETAILS_ABI", 1)?;
    info::register(m)?;
    lookup::register(m)?;
    m.add_function(wrap_pyfunction!(pd_varint, m)?)?;
    m.add_function(wrap_pyfunction!(pd_fields, m)?)?;
    m.add_function(wrap_pyfunction!(pd_value, m)?)?;
    m.add_function(wrap_pyfunction!(pd_decode_tile, m)?)?;
    Ok(())
}
