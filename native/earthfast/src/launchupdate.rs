//! Python bindings for the launcher's update question and restart decision.
//! Network access, verification, localization and process creation stay with
//! their original host adapters.
mod core;
use core::Response;
use pyo3::exceptions::{PyEOFError, PyException, PyKeyboardInterrupt, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyString};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launchupdate_enabled(disabled: bool, packaged: bool, restarted: bool) -> bool {
    core::enabled(disabled, packaged, restarted)
}

#[pyfunction]
fn launchupdate_popup(
    text: &Obj<'_>,
    windows: bool,
    title: &Obj<'_>,
    message: &Obj<'_>,
    which: &Obj<'_>,
    run: &Obj<'_>,
    process_error: &Obj<'_>,
) -> PyResult<Option<bool>> {
    if !text.is_instance_of::<PyString>() {
        return Ok(None);
    }
    // Use the host's Unicode table, just like the localization validator.
    let mut readable = false;
    for ch in text.try_iter()? {
        if ch?.call_method0("isalnum")?.is_truthy()? {
            readable = true;
            break;
        }
    }
    if !readable {
        return Ok(None);
    }
    let title = title.call0()?;
    let py = text.py();
    if windows {
        return match message.call1((text, title)) {
            Ok(code) => code.eq(6).map(Some),
            Err(e) if e.is_instance_of::<PyException>(py) => Ok(None),
            Err(e) => Err(e),
        };
    }
    core::desktop(
        &title.extract::<String>()?,
        &text.extract::<String>()?,
        |name| which.call1((name,))?.is_truthy(),
        |argv| {
            let result = match run.call1((argv,)) {
                Ok(value) => value,
                Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance(py, process_error) => {
                    return Ok(None)
                }
                Err(e) => return Err(e),
            };
            let err = result.getattr("stderr")?;
            let diagnostic = if let Ok(data) = err.cast::<PyBytes>() {
                String::from_utf8_lossy(data.as_bytes()).into_owned()
            } else if err.is_truthy()? {
                err.str()?.to_string_lossy().into_owned()
            } else {
                String::new()
            };
            let code = result.getattr("returncode")?;
            if code.eq(0)? {
                Ok(Some((0, diagnostic)))
            } else if code.eq(1)? {
                Ok(Some((1, diagnostic)))
            } else {
                Ok(None)
            }
        },
    )
}

fn confirm(
    question: &Obj<'_>,
    popup: &Obj<'_>,
    tty: &Obj<'_>,
    prompt: &Obj<'_>,
    ask: &Obj<'_>,
) -> PyResult<Response> {
    let answer = popup.call1((question,))?;
    if !answer.is_none() {
        // Only literal True accepts the offer, never a truthy object or 1.
        return Ok(
            if answer.is_instance_of::<PyBool>() && answer.is_truthy()? {
                Response::Yes
            } else {
                Response::No
            },
        );
    }
    if !tty.call0()?.is_truthy()? {
        return Ok(Response::Unavailable);
    }
    let prompt = prompt.call0()?;
    if prompt.is_none() {
        return Ok(Response::Unavailable);
    }
    let py = ask.py();
    let input = match ask.call1((format!("{question}\n\n{prompt}"),)) {
        Ok(s) if s.is_instance_of::<PyString>() => {
            s.call_method0("strip")?.call_method0("casefold")?
        }
        Ok(_) => return Ok(Response::No),
        Err(e)
            if e.is_instance_of::<PyEOFError>(py)
                || e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyKeyboardInterrupt>(py) =>
        {
            return Ok(Response::Unavailable)
        }
        Err(e) => return Err(e),
    };
    Ok(core::console(&input.cast::<PyString>()?.to_string_lossy()))
}

#[pyfunction]
fn launchupdate_offer<'py>(
    got: &Obj<'py>,
    question: &Obj<'py>,
    available: &Obj<'py>,
    popup: &Obj<'py>,
    tty: &Obj<'py>,
    prompt: &Obj<'py>,
    ask: &Obj<'py>,
    keep: &Obj<'py>,
    download: &Obj<'py>,
    net: &Obj<'py>,
    current: &Obj<'py>,
    progress: &Obj<'py>,
    failure: &Obj<'py>,
    success: &Obj<'py>,
    windows: bool,
    appimage: &Obj<'py>,
    realpath: &Obj<'py>,
    app_path: &Obj<'py>,
    replace: &Obj<'py>,
    hand_over: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = got.py();
    let no = || PyBool::new(py, false).to_owned().into_any();
    if !got.is_truthy()? {
        return Ok(no());
    }
    let latest = got.call_method1("get", ("latest",))?;
    let installed = got.call_method1("get", ("current",))?;
    let approved = core::offer(
        latest,
        |version| {
            let text = question.call1((version, &installed))?;
            if text.is_none() {
                return Ok(Response::Unavailable);
            }
            available.call1((version, &installed))?;
            confirm(&text, popup, tty, prompt, ask)
        },
        || keep.call0().map(|_| ()),
        |version| {
            let kw = PyDict::new(py);
            kw.set_item("expected_version", version)?;
            let fetched = download
                .call((net, current, py.None(), progress), Some(&kw))
                .and_then(|v| v.extract::<(Obj<'py>, Obj<'py>)>());
            match fetched {
                Ok(data) => Ok(Some(data)),
                Err(e) if e.is_instance_of::<PyException>(py) => {
                    failure.call1((e.value(py),))?;
                    Ok(None)
                }
                Err(e) => Err(e),
            }
        },
    )?;
    let Some((version, path)) = approved else {
        return Ok(no());
    };
    success.call1((version,))?;
    if !windows && appimage.call0()?.is_truthy()? {
        let same = || {
            realpath
                .call1((&path,))?
                .eq(realpath.call1((app_path.call0()?,))?)
        };
        match same() {
            Ok(true) => return replace.call1((path,)),
            Err(e) if !e.is_instance_of::<PyException>(py) => return Err(e),
            _ => {}
        }
    }
    hand_over.call0()
}

#[pyfunction]
fn launchupdate_start(
    path: &Obj<'_>,
    paths: &Obj<'_>,
    access: &Obj<'_>,
    announce: &Obj<'_>,
    clean: &Obj<'_>,
    marker: &str,
    spawn: &Obj<'_>,
    wait: &Obj<'_>,
    timeout: &Obj<'_>,
    failed: &Obj<'_>,
    exited: &Obj<'_>,
) -> PyResult<bool> {
    let py = path.py();
    if !paths.call_method1("isabs", (path,))?.is_truthy()?
        || !paths.call_method1("isfile", (path,))?.is_truthy()?
        || !access.call1((path,))?.is_truthy()?
    {
        failed.call1((path,))?;
        return Ok(false);
    }
    announce.call1((paths.call_method1("basename", (path,))?,))?;
    let env = clean.call0()?;
    env.set_item(marker, "1")?;
    let proc = match spawn.call1((env,)) {
        Ok(p) => p,
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            failed.call1((e.value(py).str()?,))?;
            return Ok(false);
        }
        Err(e) => return Err(e),
    };
    let code = match wait.call1((proc,)) {
        Ok(code) => code,
        Err(e) if e.is_instance(py, timeout) => return Ok(true),
        Err(e) => return Err(e),
    };
    if code.eq(0)? {
        return Ok(true);
    }
    exited.call1((code,))?;
    Ok(false)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_UPDATE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launchupdate_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(launchupdate_popup, m)?)?;
    m.add_function(wrap_pyfunction!(launchupdate_offer, m)?)?;
    m.add_function(wrap_pyfunction!(launchupdate_start, m)?)?;
    Ok(())
}
