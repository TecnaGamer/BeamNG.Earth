//! The header can begin with "solid" even on a binary file. Check the
//! declared length before allocation. Vertex records are only byte aligned.
use crate::dmmatmul::new_array;
use numpy::PyArrayMethods;
use pyo3::{
    prelude::*,
    types::{PyBytes, PyDict, PySlice},
};
type Obj<'py> = Bound<'py, PyAny>;

enum Invalid {
    Short,
    Length,
}

fn records(data: &[u8]) -> Result<&[u8], Invalid> {
    let header = data.get(..84).ok_or(Invalid::Short)?;
    let count = u32::from_le_bytes(header[80..84].try_into().unwrap()) as u64;
    if data.len() as u64 != 84 + 50 * count {
        return Err(Invalid::Length);
    }
    Ok(&data[84..])
}

/// Fill the caller's output directly. Nonfinite models require the host's
/// floating-point warning policy during normalization.
fn vertices(records: &[u8], dst: &mut [f64]) -> bool {
    let mut finite = true;
    for (record, points) in records.chunks_exact(50).zip(dst.chunks_exact_mut(9)) {
        for (value, bytes) in points.iter_mut().zip(record[12..48].chunks_exact(4)) {
            *value = f32::from_le_bytes(bytes.try_into().unwrap()) as f64;
            finite &= value.is_finite();
        }
    }
    finite
}

/// STL faces do not share vertices. Compute and broadcast the face normal
/// without allocating two edge arrays or an array of reciprocals.
fn normals(src: &[f64], dst: &mut [f64]) {
    for (v, out) in src.chunks_exact(9).zip(dst.chunks_exact_mut(9)) {
        let [x, y, z] = [v[3] - v[0], v[4] - v[1], v[5] - v[2]];
        let [a, b, c] = [v[6] - v[0], v[7] - v[1], v[8] - v[2]];
        let n = [y * c - z * b, z * a - x * c, x * b - y * a];
        let len = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
        let divisor = if len == 0.0 { 1.0 } else { len };
        let normalized = n.map(|q| q / divisor);
        for row in out.chunks_exact_mut(3) {
            row.copy_from_slice(&normalized);
        }
    }
}

fn unsupported(host: &Obj<'_>, msg: String) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        host.getattr("UnsupportedModelError")?.call1((msg,))?,
    ))
}

fn host_normals<'py>(np: &Obj<'py>, p: &Obj<'py>, norm: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = p.py();
    let row = |i| p.get_item(PySlice::new(py, i, isize::MAX, 3));
    let e0 = row(1)?.sub(row(0)?)?;
    let e1 = row(2)?.sub(row(0)?)?;
    let cross = np.call_method1("cross", (e0, e1))?;
    let kw = PyDict::new(py);
    kw.set_item("axis", 1)?;
    kw.set_item("keepdims", true)?;
    let lengths = norm.call((&cross,), Some(&kw))?;
    lengths.set_item(lengths.rich_compare(0, pyo3::basic::CompareOp::Eq)?, 1.)?;
    np.call_method1("repeat", (cross.div(lengths)?, 3, 0))
}

/// threedmr._load_stl's answer for the file's bytes (read by the Python).
#[pyfunction(pass_module)]
pub(super) fn stl_mesh<'py>(
    api: &Bound<'py, PyModule>,
    path: &Obj<'py>,
    data: &Bound<'py, PyBytes>,
    factor: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = api.py();
    let host = api.getattr("_host")?;
    let records = match records(data.as_bytes()) {
        Ok(records) => records,
        Err(reason) => {
            let reason = match reason {
                Invalid::Short => "file too small",
                Invalid::Length => "ASCII STL is not supported",
            };
            return Err(unsupported(
                &host,
                format!(
                    "local model {}: not a binary STL ({reason})",
                    path.call_method1("__format__", ("",))?
                ),
            )?);
        }
    };
    let n = records.len() / 50;
    let np = host.getattr("np")?;
    let p = new_array::<f64>(py, &[3 * n, 3], true)?;
    let finite = vertices(records, p.readwrite().as_slice_mut()?);
    let norm = host.getattr("dnp")?.getattr("norm")?;
    let normal = if finite && norm.is(&api.getattr("_norm")?) {
        let out = new_array::<f64>(py, &[3 * n, 3], true)?;
        normals(p.readonly().as_slice()?, out.readwrite().as_slice_mut()?);
        out.into_any()
    } else {
        host_normals(&np, &p, &norm)?
    };
    let kw = PyDict::new(py);
    kw.set_item("dtype", np.getattr("int64")?)?;
    let tris = np
        .call_method("arange", (n * 3,), Some(&kw))?
        .call_method1("reshape", (-1, 3))?;
    let uvs = np.call_method1("zeros", ((3 * n, 2), np.getattr("float64")?))?;
    let tint = if factor.is_truthy()? {
        py.import("builtins")?.call_method1("tuple", (factor,))?
    } else {
        py.None().into_bound(py)
    };
    let textures = vec![(py.None(), py.None(), tint, false, py.None(), true)];
    let mat = np.call_method1("zeros", (n, np.getattr("int64")?))?;
    Ok((p, uvs, tris, normal, textures, mat)
        .into_pyobject(py)?
        .into_any())
}
