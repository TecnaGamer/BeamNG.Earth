//! Read-only host adapters for the launcher's game folder and Steam lookups.
mod core;
use pyo3::exceptions::{PyException, PyLookupError, PyOSError, PyUnicodeDecodeError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString};
type Obj<'py> = Bound<'py, PyAny>;

fn write_ini<'py>(text: &str, expand: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(expand.py());
    for (key, value) in core::entries(text) {
        out.set_item(key, expand.call1((value,))?)?;
    }
    Ok(out)
}

#[pyfunction]
fn launch_read_ini<'py>(
    raw: &Bound<'py, PyBytes>,
    expand: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    if let Some(text) = core::utf8(raw.as_bytes()) {
        return write_ini(text, expand);
    }
    // Some Windows installations store the path in the active ANSI code
    // page. Preserve the host's codec before the previous cp1252 fallback.
    for codec in ["mbcs", "cp1252"] {
        match raw.call_method1("decode", (codec,)) {
            Ok(text) => return write_ini(text.cast::<PyString>()?.to_str()?, expand),
            Err(e)
                if e.is_instance_of::<PyUnicodeDecodeError>(raw.py())
                    || e.is_instance_of::<PyLookupError>(raw.py()) =>
            {
                continue
            }
            Err(e) => return Err(e),
        }
    }
    write_ini(&String::from_utf8_lossy(raw.as_bytes()), expand)
}

#[pyfunction]
fn launch_beamng_ini<'py>(
    environ: &Obj<'py>,
    path: &Obj<'py>,
    read: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let local = environ.call_method1("get", ("LOCALAPPDATA",))?;
    let base = if local.is_truthy()? {
        local
    } else {
        let home = path.call_method1("expanduser", ("~",))?;
        path.call_method1("join", (home, "AppData", "Local"))?
    };
    read.call1((path.call_method1("join", (base, "BeamNG", "BeamNG.drive.ini"))?,))
}

#[pyfunction]
fn launch_windows_installs<'py>(
    game: &Obj<'py>,
    saved: &Obj<'py>,
    ini: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let kw = PyDict::new(game.py());
    kw.set_item("saved", saved.call0()?)?;
    kw.set_item("ini", ini.call0()?)?;
    kw.set_item("registry", game.call_method0("read_registry_values")?)?;
    kw.set_item("steam_path", game.call_method0("read_steam_path")?)?;
    kw.set_item("manifest_dir", game.call_method0("epic_manifest_dir")?)?;
    game.call_method("find_windows", (), Some(&kw))
}

#[pyfunction]
fn launch_first_game<'py>(found: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    if found.is_truthy()? {
        Ok(Some(found.get_item(0)?.getattr("root")?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn launch_game_location<'py>(
    saved: &Obj<'py>,
    windows: bool,
    windows_dir: &Obj<'py>,
    roots: &Obj<'py>,
    path: &Obj<'py>,
    binary: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let own = saved.call0()?;
    if own.is_truthy()? {
        return if binary.is_none() {
            Ok(Some(own))
        } else {
            Ok(Some(path.call_method1("join", (own, binary))?))
        };
    }
    if windows {
        return match windows_dir.call0() {
            Ok(root) => Ok(Some(root)),
            Err(e) if e.is_instance_of::<PyException>(saved.py()) => Ok(None),
            Err(e) => Err(e),
        };
    }
    // A shaders folder and a native executable can live in different
    // libraries. Preserve the first match for each independent query.
    for lib in roots.call0()?.try_iter()? {
        let lib = lib?;
        if binary.is_none() {
            let dir = path.call_method1("join", (lib, "steamapps", "common", "BeamNG.drive"))?;
            let shaders = path.call_method1("join", (&dir, "shaders"))?;
            if path.call_method1("isdir", (shaders,))?.is_truthy()? {
                return Ok(Some(dir));
            }
        } else {
            let exe =
                path.call_method1("join", (lib, "steamapps", "common", "BeamNG.drive", binary))?;
            if path.call_method1("isfile", (&exe,))?.is_truthy()? {
                return Ok(Some(exe));
            }
        }
    }
    Ok(None)
}

#[pyfunction]
fn launch_steam_values<'py>(query: &Obj<'py>, key: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let read = |name: &str| match query.call1((key, name)).and_then(|pair| pair.get_item(0)) {
        Ok(value) => Ok(value),
        Err(e) if e.is_instance_of::<PyOSError>(query.py()) => {
            Ok(query.py().None().into_bound(query.py()))
        }
        Err(e) => Err(e),
    };
    Ok((read("SteamExe")?, read("SteamPath")?))
}

#[pyfunction]
fn launch_steam_paths<'py>(
    exe: &Obj<'py>,
    root: &Obj<'py>,
    path: &Obj<'py>,
) -> PyResult<(Option<Obj<'py>>, Option<Obj<'py>>)> {
    let program = if exe.is_truthy()? && path.call_method1("isfile", (exe,))?.is_truthy()? {
        Some(path.call_method1("normpath", (exe,))?)
    } else {
        None
    };
    let log = if root.is_truthy()? {
        let file = path.call_method1("join", (root, "logs", "console_log.txt"))?;
        Some(path.call_method1("normpath", (file,))?)
    } else {
        None
    };
    Ok((program, log))
}

#[pyfunction]
fn launch_steam_running(output: &Obj<'_>) -> PyResult<bool> {
    Ok(output.is_truthy()? && core::steam_running(output.cast::<PyBytes>()?.as_bytes()))
}

mod tasks;

fn tasklist(
    task: tasks::Task,
    run: &Obj<'_>,
    seconds: &Obj<'_>,
    expired: &Obj<'_>,
) -> PyResult<Option<bool>> {
    let py = run.py();
    let args = pyo3::types::PyList::new(py, task.command())?;
    let kw = PyDict::new(py);
    kw.set_item("capture_output", true)?;
    kw.set_item("timeout", seconds)?;
    let result = match run.call((args,), Some(&kw)) {
        Ok(result) => result,
        Err(e)
            if e.is_instance_of::<pyo3::exceptions::PyOSError>(py)
                || e.is_instance(py, expired) =>
        {
            return Ok(task.observed(None))
        }
        Err(e) => return Err(e),
    };
    let out = result.getattr("stdout")?;
    let bytes = if out.is_none() {
        &[][..]
    } else {
        out.cast::<PyBytes>()?.as_bytes()
    };
    Ok(task.observed(Some(bytes)))
}

#[pyfunction]
fn launch_probe_steam(
    run: &Obj<'_>,
    seconds: &Obj<'_>,
    expired: &Obj<'_>,
) -> PyResult<Option<bool>> {
    tasklist(tasks::Task::Steam, run, seconds, expired)
}

#[pyfunction]
fn launch_probe_launcher(
    run: &Obj<'_>,
    seconds: &Obj<'_>,
    expired: &Obj<'_>,
) -> PyResult<Option<bool>> {
    tasklist(tasks::Task::Launcher, run, seconds, expired)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_LOCATION_ABI", 1)?;
    m.add("LAUNCH_TASK_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_probe_steam, m)?)?;
    m.add_function(wrap_pyfunction!(launch_probe_launcher, m)?)?;
    m.add_function(wrap_pyfunction!(launch_read_ini, m)?)?;
    m.add_function(wrap_pyfunction!(launch_beamng_ini, m)?)?;
    m.add_function(wrap_pyfunction!(launch_windows_installs, m)?)?;
    m.add_function(wrap_pyfunction!(launch_first_game, m)?)?;
    m.add_function(wrap_pyfunction!(launch_game_location, m)?)?;
    m.add_function(wrap_pyfunction!(launch_steam_values, m)?)?;
    m.add_function(wrap_pyfunction!(launch_steam_paths, m)?)?;
    m.add_function(wrap_pyfunction!(launch_steam_running, m)?)?;
    Ok(())
}
