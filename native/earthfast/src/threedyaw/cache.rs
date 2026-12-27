//! Map cache shared by the model orientation and polygon placement paths.
//! Preserve the existing directory, decimal key, JSON and atomic staging protocol.
use crate::threedposition::{no_iter, unpack};
use pyo3::exceptions::{PyOSError, PyTypeError, PyUnboundLocalError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyTuple};

type Obj<'py> = Bound<'py, PyAny>;

fn opener<'py>(host: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = host.py();
    let globals = host.cast::<PyModule>()?.dict();
    let name = intern!(py, "open");
    if let Some(f) = globals.get_item(name)? {
        return Ok(f);
    }
    // Normal source modules keep the live builtins dictionary here. Avoid
    // importing builtins for each cache read, retaining patched open hooks.
    if let Some(b) = globals.get_item(intern!(py, "__builtins__"))? {
        if let Ok(dict) = b.cast_exact::<PyDict>() {
            if let Some(f) = dict.get_item(name)? {
                return Ok(f);
            }
        }
    }
    py.import("builtins")?.getattr(name)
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

// None indicates a suppressed error, distinct from successfully reading JSON null.
fn with_file<'py>(
    file: Obj<'py>,
    call: impl FnOnce(Obj<'py>) -> PyResult<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let py = file.py();
    let exit = file.getattr(intern!(py, "__exit__"))?;
    let f = file.call_method0(intern!(py, "__enter__"))?;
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

// str(round(x, 4)) for a coordinate: both round the exact binary value half to
// even, and four decimals of a value this small are its shortest repr.
fn degrees(x: f64) -> Option<String> {
    if !(x.abs() < 1e6) {
        return None;
    }
    let mut s = format!("{x:.4}");
    let digits = s.trim_end_matches('0').len();
    s.truncate(digits + usize::from(s.as_bytes()[digits - 1] == b'.'));
    Some(s)
}

#[pyfunction(pass_module)]
pub(super) fn _ring_cache_path<'py>(
    api: &Bound<'py, PyModule>,
    cache_dir: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = api.py();
    let host = api.getattr(intern!(py, "_host"))?;
    let join = host
        .getattr(intern!(py, "os"))?
        .getattr(intern!(py, "path"))?
        .getattr(intern!(py, "join"))?;
    let cache = join.call1((cache_dir, intern!(py, "threedmr_cache")))?;
    let round = |x: &Obj<'py>| -> PyResult<String> {
        if let Ok(f) = x.cast_exact::<PyFloat>() {
            if let Some(s) = degrees(f.value()) {
                return Ok(s);
            }
        }
        // CPython's correctly rounded decimal conversion preserves ties and signed zero.
        let v = if x.is_exact_instance_of::<PyFloat>() {
            x.clone()
        } else {
            py.get_type::<PyFloat>().call1((x,))?
        };
        let v = v.call_method1(intern!(py, "__round__"), (4,))?;
        Ok(v.str()?.to_cow()?.into_owned())
    };
    let a = round(lat)?;
    let b = round(lon)?;
    let name = format!("yaw_{a}_{b}.json");
    let file = join.call1((&cache, name))?;
    Ok((cache, file))
}

fn read_cache<'py>(
    host: &Obj<'py>,
    path: &Obj<'py>,
    prior: Option<Obj<'py>>,
    name: &str,
) -> PyResult<Obj<'py>> {
    let py = host.py();
    let read = || {
        with_file(opener(host)?.call1((path,))?, |f| {
            host.getattr(intern!(py, "json"))?
                .call_method1(intern!(py, "load"), (f,))
        })
    };
    match read() {
        Ok(Some(data)) => Ok(data),
        Ok(None) => prior.ok_or_else(|| {
            PyUnboundLocalError::new_err(format!(
                "cannot access local variable '{name}' where it is not associated with a value"
            ))
        }),
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok(PyDict::new(py).into_any())
        }
        Err(e) => Err(e),
    }
}

fn dirname<'py>(host: &Obj<'py>, path: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = host.py();
    host.getattr(intern!(py, "os"))?
        .getattr(intern!(py, "path"))?
        .call_method1(intern!(py, "dirname"), (path,))
}

fn write_cache<'py>(
    host: &Obj<'py>,
    dir: Obj<'py>,
    path: Obj<'py>,
    data: &Obj<'py>,
) -> PyResult<()> {
    let py = host.py();
    let kw = PyDict::new(py);
    kw.set_item(intern!(py, "exist_ok"), true)?;
    host.getattr(intern!(py, "os"))?
        .call_method(intern!(py, "makedirs"), (dir,), Some(&kw))?;
    let tmp = host
        .getattr(intern!(py, "staging"))?
        .call_method1(intern!(py, "tmp_for"), (&path,))?;
    with_file(opener(host)?.call1((&tmp, "w"))?, |f| {
        host.getattr(intern!(py, "json"))?
            .call_method1(intern!(py, "dump"), (data, f))
    })?;
    host.getattr(intern!(py, "staging"))?
        .call_method1(intern!(py, "replace"), (tmp, path))?;
    Ok(())
}

#[pyfunction(pass_module)]
pub(super) fn _seed_ring_cache<'py>(
    api: &Bound<'py, PyModule>,
    cache_dir: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    ring_xy: &Obj<'py>,
    tagged: &Obj<'py>,
) -> PyResult<()> {
    let py = api.py();
    let host = api.getattr(intern!(py, "_host"))?;
    let [_cache, path] =
        unpack(&host.call_method1(intern!(py, "_ring_cache_path"), (cache_dir, lat, lon))?)?;
    let data = read_cache(&host, &path, None, "data")?;
    if data.contains(intern!(py, "ring"))? {
        return Ok(());
    }
    let ring = if ring_xy.is_none() {
        ring_xy.clone()
    } else {
        ring_xy.call_method0(intern!(py, "tolist"))?
    };
    data.set_item(intern!(py, "ring"), ring)?;
    data.set_item(intern!(py, "tagged"), tagged)?;
    write_cache(&host, dirname(&host, &path)?, path, &data)
}

// f(*args)'s positional arguments, with its error for a replacement that returned no sequence.
fn histogram_args<'py>(
    api: &Bound<'py, PyModule>,
    f: &Obj<'py>,
    args: Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    if args.is_exact_instance_of::<PyTuple>() {
        return Ok(args.cast_into()?);
    }
    let ctor = args.py().get_type::<PyTuple>();
    match ctor.call1((&args,)) {
        Ok(args) => Ok(args.cast_into()?),
        Err(e) => {
            let Some(kind) = no_iter(&args)? else {
                return Err(e);
            };
            let name = if f.is(&api.getattr("_dominant_angle")?) {
                "threedmr._dominant_angle()".into()
            } else if let Some(name) = f.getattr_opt("__qualname__")? {
                match f.getattr_opt("__module__")? {
                    Some(m) if !m.is_none() && !m.eq("builtins")? => format!("{m}.{name}()"),
                    _ => format!("{name}()"),
                }
            } else {
                f.str()?.to_string()
            };
            Err(PyTypeError::new_err(format!(
                "{name} argument after * must be an iterable, not {kind}"
            )))
        }
    }
}

pub(super) enum Timeout<'py> {
    Default,
    Given(Obj<'py>),
}
fn timeout_arg<'py>(x: &Obj<'py>) -> PyResult<Timeout<'py>> {
    Ok(Timeout::Given(x.clone()))
}

#[pyfunction(pass_module,signature=(lat,lon,model_id,points_xy,cache_dir,iface=None,timeout=Timeout::Default),
 text_signature="(lat, lon, model_id, points_xy, cache_dir, iface=None, timeout=30.0)")]
#[allow(clippy::too_many_arguments)]
pub(super) fn osm_yaw<'py>(
    api: &Bound<'py, PyModule>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    model_id: &Obj<'py>,
    points_xy: &Obj<'py>,
    cache_dir: &Obj<'py>,
    iface: Option<&Obj<'py>>,
    #[pyo3(from_py_with=timeout_arg)] timeout: Timeout<'py>,
) -> PyResult<Obj<'py>> {
    let py = api.py();
    let host = api.getattr(intern!(py, "_host"))?;
    let zero = || PyFloat::new(py, 0.).into_any();
    if host
        .getattr(intern!(py, "os"))?
        .getattr(intern!(py, "environ"))?
        .call_method1(
            intern!(py, "get"),
            (host.getattr(intern!(py, "NO_YAW_ENV"))?,),
        )?
        .is_truthy()?
    {
        return Ok(zero());
    }
    let [_cache, path] =
        unpack(&host.call_method1(intern!(py, "_ring_cache_path"), (cache_dir, lat, lon))?)?;
    let yaw_key = intern!(py, "yaw");
    let cached = read_cache(&host, &path, None, "cached")?;
    let hit = || -> PyResult<Option<Obj<'py>>> {
        if cached.contains(yaw_key)? {
            return Ok(Some(
                py.get_type::<PyFloat>()
                    .call1((cached.get_item(yaw_key)?,))?,
            ));
        }
        Ok(None)
    };
    let prior = match hit() {
        Ok(Some(yaw)) => return Ok(yaw),
        Ok(None) => cached,
        Err(e) if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyOSError>(py) => {
            PyDict::new(py).into_any()
        }
        Err(e) => return Err(e),
    };
    let timeout = match timeout {
        Timeout::Default => PyFloat::new(py, 30.0).into_any(),
        Timeout::Given(x) => x,
    };
    let [ring, _tagged] = unpack(&host.call_method1(
        intern!(py, "_osm_ring_cached"),
        (lat, lon, model_id, cache_dir, iface, timeout),
    )?)?;
    let np = host.getattr(intern!(py, "np"))?;
    let points = np.call_method1(
        intern!(py, "asarray"),
        (points_xy, np.getattr(intern!(py, "float64"))?),
    )?;
    let compute = || -> PyResult<Option<Obj<'py>>> {
        if ring.is_none() || ring.len()? < 4 || points.len()? < 4 {
            return Ok(None);
        }
        // Resolve each target before evaluating its argument callbacks.
        let dominant = host.getattr(intern!(py, "_dominant_angle"))?;
        let edges = host.call_method1(intern!(py, "_edge_histogram"), (&ring,))?;
        let osm = dominant.call1(histogram_args(api, &dominant, edges)?)?;
        let dominant = host.getattr(intern!(py, "_dominant_angle"))?;
        let model = host.call_method1(intern!(py, "_knn_edge_histogram"), (&points,))?;
        let kw = PyDict::new(py);
        kw.set_item(intern!(py, "near"), &osm)?;
        let angle = dominant.call(histogram_args(api, &dominant, model)?, Some(&kw))?;
        if osm.is_none() || angle.is_none() {
            return Ok(None);
        }
        Ok(Some(host.call_method1(
            intern!(py, "_yaw_from_angles"),
            (osm, angle),
        )?))
    };
    let yaw = match compute()? {
        Some(y) => y,
        None => {
            host.getattr(intern!(py, "log"))?.call_method1(
                intern!(py, "info"),
                ("3dmr model %s: no OSM footprint, yaw 0", model_id),
            )?;
            zero()
        }
    };
    let dir = dirname(&host, &path)?;
    // The ring lookup can populate additional fields under this same key.
    let data = read_cache(&host, &path, Some(prior), "cached")?;
    data.set_item(yaw_key, &yaw)?;
    write_cache(&host, dir, path, &data)?;
    Ok(yaw)
}
