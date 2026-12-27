//! Load a player's binary STL or delegate a GLB to the shared decoder.
use super::stl;
use crate::dmmatmul::new_array;
use numpy::PyArrayMethods;
use pyo3::{
    prelude::*,
    types::{PyBytes, PyDict, PySlice},
};
type Obj<'py> = Bound<'py, PyAny>;
fn opener<'py>(host: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = host.py();
    if let Some(f) = host.cast::<PyModule>()?.dict().get_item("open")? {
        return Ok(f);
    }
    py.import("builtins")?.getattr("open")
}

// A with-suite runs __exit__ and tests its return value while the body
// exception is active (sys.exc_info and implicit exception chaining).
// The CPython 3.10 stable ABI exposes this state as a triple. From 3.11
// the interpreter derives type and traceback from the exception value.
struct Handling<'py> {
    _attached: Python<'py>,
    saved: [*mut pyo3::ffi::PyObject; 3],
}
impl<'py> Handling<'py> {
    fn enter(py: Python<'py>, err: &PyErr) -> Self {
        let kind = err.get_type(py);
        let value = err.value(py).clone();
        let tb = err
            .traceback(py)
            .map_or_else(|| py.None().into_bound(py), |tb| tb.into_any());
        let mut guard = Self {
            _attached: py,
            saved: [std::ptr::null_mut(); 3],
        };
        // SAFETY: py witnesses attachment to this thread. GetExcInfo writes
        // new references into three distinct slots. The guard owns them.
        // SetExcInfo steals the three independent owned references below.
        unsafe {
            let [k, v, t] = &mut guard.saved;
            pyo3::ffi::PyErr_GetExcInfo(k, v, t);
            pyo3::ffi::PyErr_SetExcInfo(kind.into_ptr(), value.into_ptr(), tb.into_ptr());
        }
        guard
    }
}
impl Drop for Handling<'_> {
    fn drop(&mut self) {
        let [k, v, t] = self.saved;
        // SAFETY: this non-Send guard cannot outlive Python attachment.
        // Restore the same thread's saved triple, transferring each owned
        // reference back exactly once on every return path, including errors.
        unsafe { pyo3::ffi::PyErr_SetExcInfo(k, v, t) }
    }
}

// None indicates a suppressed error, distinct from successfully reading the file.
fn with_file<'py>(
    file: Obj<'py>,
    call: impl FnOnce(Obj<'py>) -> PyResult<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let py = file.py();
    let exit = file.getattr("__exit__")?;
    let f = file.call_method0("__enter__")?;
    match call(f) {
        Ok(result) => {
            exit.call1((py.None(), py.None(), py.None()))?;
            Ok(Some(result))
        }
        Err(e) => {
            let _active = Handling::enter(py, &e);
            if exit
                .call1((e.get_type(py), e.value(py), e.traceback(py)))?
                .is_truthy()?
            {
                Ok(None)
            } else {
                Err(e)
            }
        }
    }
}
fn read<'py>(host: &Obj<'py>, path: &Obj<'py>, var: &str) -> PyResult<Obj<'py>> {
    with_file(opener(host)?.call1((path, "rb"))?, |f| {
        f.call_method0("read")
    })?
    .ok_or_else(|| {
        pyo3::exceptions::PyUnboundLocalError::new_err(format!(
            "cannot access local variable '{var}' where it is not associated with a value"
        ))
    })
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

#[pyfunction(pass_module)]
pub(super) fn _load_stl<'py>(
    api: &Bound<'py, PyModule>,
    path: &Obj<'py>,
    factor: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = api.py();
    let host = api.getattr("_host")?;
    let data = read(&host, path, "data")?;
    let data = if data.is_instance_of::<PyBytes>() {
        data
    } else {
        py.import("builtins")?.call_method1("bytes", (&data,))?
    };
    let bytes = data.cast::<PyBytes>()?.as_bytes();
    let records = match stl::records(bytes) {
        Ok(records) => records,
        Err(reason) => {
            let reason = match reason {
                stl::Invalid::Short => "file too small",
                stl::Invalid::Length => "ASCII STL is not supported",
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
    let finite = stl::vertices(records, p.readwrite().as_slice_mut()?);
    let norm = host.getattr("dnp")?.getattr("norm")?;
    let normal = if finite && norm.is(&api.getattr("_norm")?) {
        let out = new_array::<f64>(py, &[3 * n, 3], true)?;
        stl::normals(p.readonly().as_slice()?, out.readwrite().as_slice_mut()?);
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

#[pyfunction(pass_module)]
pub(super) fn load_local_model<'py>(
    api: &Bound<'py, PyModule>,
    cache_dir: &Obj<'py>,
    entry: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = api.py();
    let host = api.getattr("_host")?;
    let paths = host.getattr("os")?.getattr("path")?;
    let path = paths.call_method1(
        "join",
        (cache_dir, "threedmr_cache", entry.get_item("file")?),
    )?;
    let ext = paths
        .call_method1("splitext", (entry.get_item("file")?,))?
        .get_item(1)?
        .call_method0("lower")?;
    if ext.eq(".glb")? {
        let glb = read(&host, &path, "glb")?;
        let kw = PyDict::new(py);
        kw.set_item("model_id", entry.call_method1("get", ("id",))?)?;
        return host.call_method("gltf_mesh", (glb,), Some(&kw));
    }
    if ext.eq(".stl")? {
        return host.call_method1("_load_stl", (path, entry.call_method1("get", ("factor",))?));
    }
    let id = entry.call_method1("get", ("id", entry.call_method1("get", ("file",))?))?;
    Err(unsupported(
        &host,
        format!(
            "local model {}: unsupported file type {}",
            id.call_method1("__format__", ("",))?,
            ext.repr()?
        ),
    )?)
}
