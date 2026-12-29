//! Load the pinned wind data and share the read-only column cache among workers.
use numpy::{PyArray1, PyArrayMethods, PyUntypedArray, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyEOFError, PyKeyError, PyOSError, PyTypeError, PyValueError},
    prelude::*,
    types::{PyBytes, PyDict, PyString, PyTuple},
};
type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

// File and NpzFile context managers must close even on extraction errors.
fn managed<'py, T>(manager: &Obj<'py>, work: impl FnOnce(&Obj<'py>) -> PyResult<T>) -> PyResult<T> {
    let py = manager.py();
    if manager.cast_exact::<PyUntypedArray>().is_ok() {
        return Err(PyTypeError::new_err(
            "'numpy.ndarray' object does not support the context manager protocol",
        ));
    }
    let exit = manager.getattr("__exit__")?;
    let item = manager.call_method0("__enter__")?;
    let result = work(&item);
    match &result {
        Ok(_) => exit.call1((py.None(), py.None(), py.None()))?,
        Err(e) => exit.call1((e.get_type(py), e.value(py), e.traceback(py)))?,
    };
    result
}
fn open<'py>(py: Python<'py>, path: &Obj<'py>, mode: &str) -> PyResult<Obj<'py>> {
    py.import("builtins")?.call_method1("open", (path, mode))
}
fn data_error(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyOSError>(py)
        || e.is_instance_of::<PyValueError>(py)
        || e.is_instance_of::<PyTypeError>(py)
}

#[pyfunction]
pub(super) fn wt_load<'py>(cx: &Ctx<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let load = || -> PyResult<Obj<'py>> {
        let raw = managed(&open(py, &cx.getattr("DATA_PATH")?, "rb")?, |source| {
            source.call_method0("read")
        })?;
        // Normalize only for the pinned digest. JSON sees the original bytes.
        let lf = raw.call_method1(
            "replace",
            (PyBytes::new(py, b"\r\n"), PyBytes::new(py, b"\n")),
        )?;
        let hex = cx
            .getattr("hashlib")?
            .call_method1("sha256", (lf,))?
            .call_method0("hexdigest")?;
        if hex.ne(cx.getattr("DATA_SHA256")?)? {
            return Err(PyValueError::new_err(
                "Phase 1 OSM snapshot differs from its pinned fingerprint",
            ));
        }
        let doc = cx.getattr("json")?.call_method1("loads", (raw,))?;
        let features = cx.call_method1("selected_from_document", (doc,))?;
        if features.len()? != 1 {
            return Err(PyValueError::new_err(
                "Phase 1 snapshot must contain the selected turbine",
            ));
        }
        Ok(features)
    };
    match load() {
        Err(e) if data_error(py, &e) => {
            cx.getattr("log")?
                .call_method1("warning", ("wind turbine omitted: %s", e.value(py)))?;
            Ok(PyTuple::empty(py).into_any())
        }
        value => value,
    }
}

#[pyfunction]
pub(super) fn wt_mirror_dir<'py>(cx: &Ctx<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let builtins = py.import("builtins")?;
    let base = builtins.call_method1("getattr", (py.import("revisit")?, "CACHE_DIR", py.None()))?;
    if !base.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    let prefix = cx
        .getattr("INDEX_SHA256")?
        .get_item(builtins.call_method1("slice", (16,))?)?;
    cx.getattr("os")?
        .getattr("path")?
        .call_method1("join", (base, "turbines", prefix))
}

fn column<'py>(path: &Obj<'py>, d: &Obj<'py>, name: &Obj<'py>) -> PyResult<Obj<'py>> {
    path.call_method1("join", (d, name.add(".npy")?))
}

#[pyfunction]
pub(super) fn wt_mapped<'py>(cx: &Ctx<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let d = cx.call_method0("_mirror_dir")?;
    if d.is_none() {
        return Ok(d);
    }
    let mapped = || -> PyResult<Obj<'py>> {
        let np = cx.getattr("np")?;
        let path = cx.getattr("os")?.getattr("path")?;
        let arrays = PyDict::new(py);
        let opts = PyDict::new(py);
        opts.set_item("allow_pickle", false)?;
        opts.set_item("mmap_mode", "r")?;
        for name in cx.getattr("INDEX_COLUMNS")?.try_iter()? {
            let name = name?;
            let data = np.call_method("load", (column(&path, &d, &name)?,), Some(&opts))?;
            arrays.set_item(name, np.call_method1("asarray", (data,))?)?;
        }
        Ok(arrays.into_any())
    };
    match mapped() {
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyEOFError>(py) =>
        {
            Ok(py.None().into_bound(py))
        }
        result => result,
    }
}

fn publish<'py>(cx: &Ctx<'py>, d: &Obj<'py>, arrays: &Bound<'py, PyDict>) -> PyResult<()> {
    let py = cx.py();
    let staging = py.import("staging")?;
    let os = cx.getattr("os")?;
    let np = cx.getattr("np")?;
    let path = os.getattr("path")?;
    let opts = PyDict::new(py);
    opts.set_item("exist_ok", true)?;
    os.call_method("makedirs", (d,), Some(&opts))?;
    for (name, a) in arrays.iter() {
        let dst = column(&path, d, &name)?;
        if !path.call_method1("exists", (&dst,))?.is_truthy()? {
            let tmp = staging.call_method1("tmp_for", (&dst,))?;
            let args = PyDict::new(py);
            args.set_item("allow_pickle", false)?;
            managed(&open(py, &tmp, "wb")?, |file| {
                np.call_method("save", (file, a), Some(&args))
            })?;
            staging.call_method1("replace", (tmp, dst))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn wt_decompressed<'py>(cx: &Ctx<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = cx.py();
    let np = cx.getattr("np")?;
    let opts = PyDict::new(py);
    opts.set_item("allow_pickle", false)?;
    let archive = np.call_method("load", (cx.getattr("INDEX_PATH")?,), Some(&opts))?;
    let arrays = managed(&archive, |data| {
        let arrays = PyDict::new(py);
        for name in cx.getattr("INDEX_COLUMNS")?.try_iter()? {
            let name = name?;
            let a = data.get_item(&name)?;
            // The bundled one-dimensional NPY members are already independent
            // arrays. Avoid copying the largest decompressed column twice.
            let owned = if let Ok(v) = a.cast_exact::<PyUntypedArray>() {
                v.ndim() == 1
                    && v.is_c_contiguous()
                    && a.getattr("flags")?.getattr("owndata")?.is_truthy()?
                    && a.getattr("flags")?.getattr("writeable")?.is_truthy()?
            } else {
                false
            };
            arrays.set_item(
                name,
                if owned {
                    a
                } else {
                    np.call_method1("array", (a,))?
                },
            )?;
        }
        Ok(arrays)
    })?;
    let d = cx.call_method0("_mirror_dir")?;
    if !d.is_none() {
        if let Err(e) = publish(cx, &d, &arrays) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
            cx.getattr("log")?.call_method1(
                "debug",
                ("wind turbine index copy not written: %s", e.value(py)),
            )?;
        }
    }
    Ok(arrays)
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
    Some(
        lat.iter()
            .zip(lon)
            .zip(ids)
            .zip(kind)
            .enumerate()
            .all(|(i, (((&la, &lo), &id), &k))| {
                la.abs() <= 85.
                    && lo.abs() <= 180.
                    && (i == 0 || la >= lat[i - 1])
                    && id > 0
                    && k <= 1
            }),
    )
}

fn validate<'py>(cx: &Ctx<'py>, arrays: &Obj<'py>) -> PyResult<()> {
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

#[pyfunction]
pub(super) fn wt_index<'py>(cx: &Ctx<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let load = || -> PyResult<Obj<'py>> {
        managed(&open(py, &cx.getattr("INDEX_PATH")?, "rb")?, |file| {
            let digest = cx.getattr("hashlib")?.call_method0("sha256")?;
            loop {
                let chunk = file.call_method1("read", (1024 * 1024,))?;
                if chunk.eq(PyBytes::new(py, b""))? {
                    break;
                }
                digest.call_method1("update", (chunk,))?;
            }
            if digest
                .call_method0("hexdigest")?
                .ne(cx.getattr("INDEX_SHA256")?)?
            {
                return Err(PyValueError::new_err(
                    "global turbine index differs from its source fingerprint",
                ));
            }
            Ok(())
        })?;
        let cached = cx.call_method0("_mapped")?;
        let arrays = if cached.is_truthy()? {
            cached
        } else {
            cx.call_method0("_decompressed")?
        };
        validate(cx, &arrays)?;
        Ok(arrays)
    };
    match load() {
        Err(e) if data_error(py, &e) || e.is_instance_of::<PyKeyError>(py) => {
            cx.getattr("log")?.call_method1("warning",("global wind turbine index unavailable; retaining verified Happy Jack fallback: %s",e.value(py)))?;
            Ok(py.None().into_bound(py))
        }
        result => result,
    }
}
